"""生成 GitHub Release 的说明文本。

标题顺序固定为：更新说明 → 下载说明 → 完整历史。

    ## 更新说明
    <docs/CHANGELOG.md 中对应版本的段落；没有该段落时省略这一节>

    ## 下载说明
    <固定的安装指引>

    ## 完整历史
    - <short> <subject>        （上一个发布 tag 到 HEAD）

版本号唯一来源是 ``pyproject.toml`` 的 ``[project].version``（带 ``v`` 前缀，
如 ``v2026.10.2``），Release tag 固定为 ``v<版本>``。发版流程：先在
``docs/CHANGELOG.md`` 写好 ``## v<版本>`` 段落并 bump pyproject 版本、打 tag
推送，再触发 Publish 工作流。

用法：
    python tools/release_notes.py version                             # 版本号，如 2026.10.2
    python tools/release_notes.py tag                                 # 期望的 tag，如 v2026.10.2
    python tools/release_notes.py check-tag --actual v2026.10.2       # 校验推送的 tag
    python tools/release_notes.py body --output body.md               # 完整说明
"""

import argparse
import re
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / 'pyproject.toml'
DEFAULT_CHANGELOG = REPO_ROOT / 'docs' / 'CHANGELOG.md'
TAG_PREFIX = 'v'
LEGACY_TAG_PREFIX = 'kaa-v'
CHANGELOG_HEADING = '##'

# 完整历史的条数上限：仅在没有上一个 tag 时生效，避免首次发布时贴进整部历史
HISTORY_LIMIT = 50

DOWNLOAD_NOTE = """## 下载说明
已安装用户可直接启动程序，自动更新到最新版本，无需重复下载。
本 Release 附有 wheel 与 sdist 构建产物，可用于离线安装。"""

_VERSION_RE = re.compile(
    r'^(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?'
    r'(?:[-.]?(?:b|beta)(\d+)|[-.]?(?:rc)(\d+))?',
    re.IGNORECASE,
)


class ReleaseNotesError(Exception):
    """发布流程失败基类。"""


class ProjectVersionNotFoundError(ReleaseNotesError):
    """pyproject.toml 中找不到 [project].version 时抛出。"""


class GitCommandError(ReleaseNotesError):
    """git 命令执行失败时抛出。"""


class TagMismatchError(ReleaseNotesError):
    """推送的 tag 与项目版本不一致时抛出。"""


def run_git(*args: str) -> str:
    """在仓库根目录执行 git 命令并返回 stdout。

    :param args: git 子命令及其参数。
    :return: 去除首尾空白后的 stdout。
    :raises GitCommandError: 命令返回非零退出码时。
    """
    result = subprocess.run(
        ['git', *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='strict',
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or 'git command failed'
        raise GitCommandError(f'git {" ".join(args)} failed: {message}')
    return result.stdout.strip()


def read_project_version() -> str:
    """从 pyproject.toml 的 [project] 段读取版本号并去掉 v 前缀。

    :return: 版本号，如 ``2026.10.2``。
    :raises ProjectVersionNotFoundError: [project] 段没有静态 version 时。
    """
    in_project = False
    for line in PYPROJECT.read_text(encoding='utf-8').splitlines():
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            in_project = stripped == '[project]'
            continue
        if not in_project:
            continue
        match = re.match(r'version\s*=\s*[\'"]([^\'"]+)[\'"]', stripped)
        if match is not None:
            raw = match.group(1)
            return raw[1:] if raw[:1] in ('v', 'V') else raw
    raise ProjectVersionNotFoundError(f'No [project].version found in {PYPROJECT}')


def expected_tag(version: str) -> str:
    """返回版本对应的 Release tag。

    :param version: 版本号，如 ``2026.10.2``。
    :return: tag，如 ``v2026.10.2``。
    """
    return f'{TAG_PREFIX}{version}'


def check_tag(actual: str, version: str) -> None:
    """校验推送的 tag 是否等于项目版本对应的 tag。

    :param actual: 事件中的 tag 名。
    :param version: 项目版本号。
    :raises TagMismatchError: 两者不一致时。
    """
    want = expected_tag(version)
    if actual != want:
        raise TagMismatchError(f'Pushed tag "{actual}" does not match expected tag "{want}"')


def version_key(value: str) -> str:
    """把 tag/版本号转换成可比较的定长字符串，非法形式排在最前（视为更旧）。"""
    match = _VERSION_RE.match(
        value.removeprefix(LEGACY_TAG_PREFIX).removeprefix(TAG_PREFIX).lstrip('vV')
    )
    if match is None:
        return '0' * 32
    major, minor, patch, build, beta, rc = match.groups()
    if beta is not None:
        stage, seq = 0, int(beta)
    elif rc is not None:
        stage, seq = 1, int(rc)
    else:
        stage, seq = 2, 0
    return (
        f'{int(major):06d}{int(minor or 0):06d}{int(patch or 0):06d}'
        f'{int(build or 0):06d}{stage:02d}{seq:06d}'
    )


def list_tags() -> list[str]:
    """列出本项目的 tag，按版本号倒序。

    仓库里 ``bs-v*`` 属于其它项目，必须排除；历史 ``kaa-v*`` 是同项目的旧命名，
    继续参与「上一个发布 tag」的比较。
    """
    tags = set()
    for pattern in (f'{TAG_PREFIX}*', f'{LEGACY_TAG_PREFIX}*'):
        output = run_git('tag', '--list', '--sort=-v:refname', pattern)
        tags.update(line.strip() for line in output.splitlines() if line.strip())
    return sorted(tags, key=version_key, reverse=True)


def find_previous_tag(version: str) -> str | None:
    """找出严格早于当前版本的最新 tag；没有则返回 None。"""
    current = version_key(version)
    older = [tag for tag in list_tags() if version_key(tag) < current]
    if not older:
        return None
    return max(older, key=version_key)


def extract_changelog_section(changelog_path: Path, tag: str) -> str | None:
    """取 CHANGELOG 里对应 tag 的段落；没有该段落或内容为空时返回 None。

    tag 为 ``v<版本>``（历史 ``kaa-v<版本>`` 亦可识别），CHANGELOG 标题为 ``## v<版本>``。
    """
    version = tag.removeprefix(LEGACY_TAG_PREFIX).removeprefix(TAG_PREFIX)
    heading = f'v{version}'
    content = changelog_path.read_text(encoding='utf-8')
    pattern = re.compile(
        rf'^{re.escape(CHANGELOG_HEADING)}\s+{re.escape(heading)}\s*$\n'
        rf'(?P<body>.*?)(?=^{re.escape(CHANGELOG_HEADING)}\s+|\Z)',
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(content)
    if match is None:
        return None
    body = match.group('body').strip()
    return body or None


def format_commit_history(previous_tag: str | None) -> str:
    """上一个 tag 到 HEAD 的提交列表；无上一个 tag 时取最近若干条。"""
    if previous_tag is None:
        args = ('log', f'--max-count={HISTORY_LIMIT}', '--format=- %h %s', 'HEAD')
    else:
        args = ('log', '--format=- %h %s', f'{previous_tag}..HEAD')
    history = run_git(*args).strip()
    if not history:
        raise ReleaseNotesError(f'No commit history found for the range of {previous_tag or "HEAD"}')
    return history


def build_release_body(
    version: str,
    changelog_path: Path = DEFAULT_CHANGELOG,
) -> str:
    """拼装 Release 说明文本。

    :param version: 版本号。
    :param changelog_path: CHANGELOG.md 路径。
    :return: Markdown 文本。
    """
    tag = expected_tag(version)
    changelog = extract_changelog_section(changelog_path, tag)
    history = format_commit_history(find_previous_tag(version))
    parts = []
    # CHANGELOG 里没有（或为空的）对应段落时直接省略「更新说明」，不视为错误
    if changelog:
        parts += ['## 更新说明', changelog]
    parts += [DOWNLOAD_NOTE, '## 完整历史', history]
    return '\n\n'.join(parts) + '\n'


def command_version(args: argparse.Namespace) -> int:
    print(read_project_version())
    return 0


def command_tag(args: argparse.Namespace) -> int:
    print(expected_tag(read_project_version()))
    return 0


def command_check_tag(args: argparse.Namespace) -> int:
    check_tag(args.actual, read_project_version())
    print(f'Tag "{args.actual}" matches project version')
    return 0


def command_body(args: argparse.Namespace) -> int:
    version = args.version or read_project_version()
    body = build_release_body(version, args.changelog)
    args.output.write_text(body, encoding='utf-8')
    print(f'Release body for {expected_tag(version)} written to {args.output}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Prepare release notes from CHANGELOG and git history.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    version_parser = subparsers.add_parser('version', help='Print the version from pyproject.toml.')
    version_parser.set_defaults(func=command_version)

    tag_parser = subparsers.add_parser('tag', help='Print the release tag expected for the project version.')
    tag_parser.set_defaults(func=command_tag)

    check_parser = subparsers.add_parser('check-tag', help='Verify a pushed tag matches the project version.')
    check_parser.add_argument('--actual', required=True, help='Tag name from the push event.')
    check_parser.set_defaults(func=command_check_tag)

    body_parser = subparsers.add_parser('body', help='Generate the release body markdown.')
    body_parser.add_argument('--output', type=Path, required=True, help='Output markdown path.')
    body_parser.add_argument(
        '--version',
        default=None,
        help='Override the version (default: read from pyproject.toml).',
    )
    body_parser.add_argument(
        '--changelog',
        type=Path,
        default=DEFAULT_CHANGELOG,
        help=f'Path to CHANGELOG.md (default: {DEFAULT_CHANGELOG})',
    )
    body_parser.set_defaults(func=command_body)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())

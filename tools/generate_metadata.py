"""把 docs/CHANGELOG.md 写入 kaa/metadata.py，供应用内「更新日志」展示。

justfile 的 generate-metadata recipe 与此处逻辑一致；CI 用它避免依赖 just。
"""

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = REPO_ROOT / 'docs' / 'CHANGELOG.md'
OUTPUT = REPO_ROOT / 'kaa' / 'metadata.py'


def generate_metadata() -> Path:
    """生成 kaa/metadata.py。

    :return: 生成文件的路径。
    """
    content = CHANGELOG.read_text(encoding='utf-8')
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(f'CHANGELOG = """\n{content}\n"""', encoding='utf-8')
    return OUTPUT


if __name__ == '__main__':
    print(f'Wrote {generate_metadata()}')

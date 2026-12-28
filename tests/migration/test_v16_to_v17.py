"""V16 → V17 DMM 启动配置重构迁移测试。"""
import json

from kotonebot.app.profile import MigrationContext, ProfilePaths

from kaa.config.migrations import ProfileV16ToV17


def make_ctx(tmp_path) -> MigrationContext:
    profiles = tmp_path / 'conf' / 'profiles'
    profiles.mkdir(parents=True, exist_ok=True)
    paths = ProfilePaths(root=tmp_path / 'conf')
    return MigrationContext(paths=paths, profiles=[])


def write_profile(tmp_path, name: str, data: dict):
    f = tmp_path / 'conf' / 'profiles' / f'{name}.json'
    f.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return f


def test_migrates_bypass_to_assistant(tmp_path):
    make_ctx(tmp_path)
    write_profile(tmp_path, 'p1', {
        'version': 16,
        'tasks': {'start_game': {'dmm_bypass': True, 'dmm_game_path': 'D:/Games/gakumas/gakumas.exe'}},
    })
    ctx = make_ctx(tmp_path)
    step = ProfileV16ToV17()
    assert step.check_needed(ctx)
    step.apply(ctx)
    data = json.loads((tmp_path / 'conf' / 'profiles' / 'p1.json').read_text(encoding='utf-8'))
    assert data['version'] == 17
    assert data['dmm']['launch_method'] == 'assistant'
    start = data['tasks']['start_game']
    assert 'dmm_bypass' not in start
    assert 'dmm_game_path' not in start


def test_migrates_non_bypass_to_official(tmp_path):
    make_ctx(tmp_path)
    write_profile(tmp_path, 'p1', {
        'version': 16,
        'tasks': {'start_game': {'dmm_bypass': False}},
    })
    ctx = make_ctx(tmp_path)
    step = ProfileV16ToV17()
    step.apply(ctx)
    data = json.loads((tmp_path / 'conf' / 'profiles' / 'p1.json').read_text(encoding='utf-8'))
    assert data['version'] == 17
    assert 'launch_method' not in data.get('dmm', {})
    assert 'dmm_bypass' not in data['tasks']['start_game']


def test_skips_new_profile(tmp_path):
    make_ctx(tmp_path)
    write_profile(tmp_path, 'p1', {'version': 17, 'dmm': {'launch_method': 'official'}})
    ctx = make_ctx(tmp_path)
    step = ProfileV16ToV17()
    assert not step.check_needed(ctx)
    step.apply(ctx)
    data = json.loads((tmp_path / 'conf' / 'profiles' / 'p1.json').read_text(encoding='utf-8'))
    assert data['dmm'] == {'launch_method': 'official'}

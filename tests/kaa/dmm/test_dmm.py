"""kaa.dmm 单元测试 (全部 mock, 不访问真实 API)。"""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kaa.dmm import errors as dmm_errors
from kaa.dmm import games, update
from kaa.dmm.games import LaunchInfo
from kaa.dmm.session import DgpSession, get_client_version


def make_response(json_data):
    res = MagicMock()
    res.json.return_value = json_data
    return res


class TestErrors:
    def test_check_response_ok(self):
        assert dmm_errors.check_response({'result_code': 100, 'data': {}})['result_code'] == 100

    def test_check_response_login_required(self):
        with pytest.raises(dmm_errors.DmmLoginRequiredError):
            dmm_errors.check_response({'result_code': 203, 'error': 'login required'})

    def test_check_response_version_too_old(self):
        with pytest.raises(dmm_errors.DmmVersionTooOldError):
            dmm_errors.check_response({'result_code': 912, 'error': 'old version'})

    def test_check_response_unknown_code(self):
        with pytest.raises(dmm_errors.DmmApiError):
            dmm_errors.check_response({'result_code': 999, 'error': 'x'})


class TestSession:
    def test_headers_contain_token(self):
        s = DgpSession('tok123')
        assert s.get_headers()['actauth'] == 'tok123'

    def test_headers_without_token(self):
        s = DgpSession()
        assert 'actauth' not in s.get_headers()

    def test_launch_payload_cl(self):
        s = DgpSession()
        s.post_device_dgp = MagicMock(return_value=make_response({'result_code': 100, 'data': {'sign': 'x'}}))
        data = s.launch('gakumas', 'GCL')
        assert data['sign'] == 'x'
        url = s.post_device_dgp.call_args[0][0]
        assert url.endswith('/v5/r2/launch/cl')

    def test_launch_pkg(self):
        s = DgpSession()
        s.post_device_dgp = MagicMock(return_value=make_response({'result_code': 100, 'data': {}}))
        s.launch('game', 'GMAIN')
        assert s.post_device_dgp.call_args[0][0].endswith('/v5/r2/launch/pkg')

    def test_unknown_game_type(self):
        with pytest.raises(ValueError):
            DgpSession().launch('game', 'XXX')

    def test_client_version_fetch_failure_falls_back(self):
        import kaa.dmm.session as session_mod
        saved = session_mod._version_cache
        session_mod._version_cache = None
        try:
            with patch('requests.get', side_effect=Exception('offline')):
                assert get_client_version() == session_mod._DGP5_VERSION_FALLBACK
        finally:
            session_mod._version_cache = saved


class TestGameFile:
    def make_file(self, tmp_path, content=b'hello'):
        path = tmp_path / 'data' / 'file.bin'
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        import hashlib

        return update.GameFile(
            local_path='/file.bin', url_path='file.bin', size=len(content),
            hash=hashlib.md5(content).hexdigest(), timestamp=123456,
            check_hash=True, force_delete=False,
        )

    def test_is_intact(self, tmp_path):
        f = self.make_file(tmp_path)
        assert f.is_intact(tmp_path / 'data')

    def test_is_intact_corrupted(self, tmp_path):
        f = self.make_file(tmp_path, b'hello')
        (tmp_path / 'data' / 'file.bin').write_bytes(b'world')
        assert not f.is_intact(tmp_path / 'data')

    def test_mark_and_is_marked(self, tmp_path):
        f = self.make_file(tmp_path)
        f.mark(tmp_path / 'data')
        assert f.is_marked(tmp_path / 'data')

    def test_force_delete(self, tmp_path):
        f = self.make_file(tmp_path)
        gone = update.GameFile(local_path='/file.bin', url_path='f', size=0, hash='',
                               timestamp=0, check_hash=True, force_delete=True)
        path = f.path(tmp_path / 'data')
        assert path.exists()
        # force_delete 文件在 outdated 流程中被删除
        result = update.GameFiles(
            session=MagicMock(), domain='d', signature={},
            files=[gone, f],
        ).outdated(tmp_path / 'data', False, update.UpdateProgress())
        assert not path.exists()
        assert result == [f]


class TestDownloadOrder:
    def test_order_exists_and_complete(self):
        files = [update.GameFile(f'/f{i}.bin', f'f{i}.bin', size=s, hash='', timestamp=0,
                                 check_hash=True, force_delete=False)
                 for i, s in enumerate([100, 1, 50, 2])]
        order = update.GameFiles.download_order(files)
        assert sorted(f.local_path for f in order) == sorted(f.local_path for f in files)
        assert order[0].size == 100


class TestSignature:
    def test_signature_of(self):
        sign = 'CloudFront-Policy=p; CloudFront-Signature=s; CloudFront-Key-Pair-Id=k'
        assert update.GameFiles.signature_of(sign) == {'Policy': 'p', 'Signature': 's', 'Key-Pair-Id': 'k'}


class TestLaunchInfo:
    def test_from_response(self):
        info = LaunchInfo.from_response('gakumas', {
            'title': 'Gakumas', 'latest_version': '1.0.0', 'exec_file_name': 'gakumas.exe',
            'execute_args': '/viewer_id=1 /open_id=2', 'sign': 'sig', 'file_list_url': '/files',
        })
        assert info.execute_args == ['/viewer_id=1', '/open_id=2']
        assert info.latest_version == '1.0.0'
        cmd = games.build_launch_command(info, Path('D:/Games/gakumas'))
        assert cmd[0].endswith('gakumas.exe')
        assert cmd[1:] == ['/viewer_id=1', '/open_id=2']


class TestDmmgameCnf:
    def _write_cnf(self, tmp_path):
        cnf_dir = tmp_path / 'dmmgameplayer5'
        cnf_dir.mkdir()
        config = {'contents': [{'productId': 'gakumas', 'detail': {'path': 'D:/Games/gakumas', 'version': '1.0.0'}}]}
        (cnf_dir / 'dmmgame.cnf').write_text(json.dumps(config), encoding='utf-8')
        return cnf_dir

    @patch('kaa.dmm.games._dmm_auth.local_dmm_data_dir')
    def test_local_game_info(self, mock_dir, tmp_path):
        self._write_cnf(tmp_path)
        mock_dir.return_value = tmp_path / 'dmmgameplayer5'
        info = games.local_game_info('gakumas')
        assert info is not None
        assert info['detail']['path'] == 'D:/Games/gakumas'
        assert games.local_game_info('other') is None

    @patch('kaa.dmm.games._dmm_auth.local_dmm_data_dir')
    def test_set_local_version(self, mock_dir, tmp_path):
        cnf_dir = self._write_cnf(tmp_path)
        mock_dir.return_value = cnf_dir
        assert games.set_local_version('gakumas', '2.0.0')
        info = games.local_game_info('gakumas')
        assert info is not None
        assert info['detail']['version'] == '2.0.0'
        assert (cnf_dir / 'dmmgame.cnf.bak').exists()


class TestUpdateProgressCallback:
    def test_callback_emits_and_throttles(self):
        from kaa.dmm import update as upd

        received: list[dict] = []
        # 大节流间隔：start 强制发出 1 次，后续 add 全部被节流
        p = upd.UpdateProgress(on_update=received.append, callback_interval=100.0)
        p.start(upd.UpdatePhase.DOWNLOAD, 1000)
        assert len(received) == 1 and received[0]['total'] == 1000
        p.add(500)
        assert len(received) == 1  # 被节流
        assert p.snapshot()['done'] == 500
        for _ in range(10):
            p.add(1)
        assert len(received) == 1  # 仍然被节流

    def test_no_callback_by_default(self):
        from kaa.dmm import update as upd

        p = upd.UpdateProgress()
        p.start(upd.UpdatePhase.CHECK, 100)
        p.add(1)  # 不应抛异常

    def test_payload_fields(self):
        from kaa.dmm import update as upd

        p = upd.UpdateProgress()
        p.start(upd.UpdatePhase.DOWNLOAD, 2 * 1024 * 1024)
        p.add(1024 * 1024)
        snap = p.snapshot()
        assert snap['percent'] == 50.0
        assert snap['sizeText'].endswith('MB')
        assert isinstance(snap['speed'], float)
        assert 'speedText' in snap

    def test_events_emit_task_progress(self):
        from kaa.events import Event, KaaEvents

        ev = KaaEvents()
        got: list[dict] = []
        ev.task_progress += got.append
        ev.emit_task_progress('t', 'phase', percent=1.0, done=1, total=2, speed=3.0, speed_text='x', size_text='y')
        assert got == [{'taskId': 't', 'phase': 'phase', 'percent': 1.0, 'done': 1,
                        'total': 2, 'speed': 3.0, 'speedText': 'x', 'sizeText': 'y'}]
        # Event 语义：-= 注销后不再触发
        ev.task_progress -= got.append
        ev.emit_task_progress('t', 'p', percent=0, done=0, total=0)
        assert len(got) == 1
        assert isinstance(ev.task_progress, Event)

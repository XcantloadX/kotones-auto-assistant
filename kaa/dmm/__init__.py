"""kaa 的 DMM 支持底层 API 包。

参考 DMMGamePlayerFastLauncher (https://github.com/fa0311/DMMGamePlayerFastLauncher) 实现。
本包只提供 DMM Game Player 相关的 HTTP API 封装，不接入 kaa 的 config/UI/task 体系。

模块:
- session: DgpSession, 模拟 DMM Game Player 客户端的 HTTP 会话
- auth: token 缓存、从本机 DMM 客户端提取 token、登录流程
- games: 游戏相关 API (mygames / launch / install)
- update: 检查更新与文件下载
"""
from kaa.dmm import errors
from kaa.dmm.games import LaunchInfo, MyGame
from kaa.dmm.session import DgpSession

# kaa 目前只支持的游戏。product_id 见 dmmgame.cnf / DMM 商店 URL。
GAKUMAS_PRODUCT_ID = 'gakumas'
# gakumas 是 cloud list 类型游戏, launch/install 走 /v5/r2/launch/cl。
GAKUMAS_GAME_TYPE = 'GCL'

__all__ = ['DgpSession', 'LaunchInfo', 'MyGame', 'errors']

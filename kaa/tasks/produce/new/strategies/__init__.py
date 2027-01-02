"""培育策略包。

对外暴露抽象基类 :class:`ProduceStrategy` 与默认实现 :class:`StandardStrategy`，
Controller 只需依赖抽象基类即可与任意策略解耦。
"""

from .base import ProduceStrategy, HifProduceStrategy
from .standard import StandardStrategy
from .hif_grind import HifGrindStrategy
from .hif_play import HifPlayStrategy

__all__ = ['ProduceStrategy', 'HifProduceStrategy', 'StandardStrategy', 'HifGrindStrategy', 'HifPlayStrategy']
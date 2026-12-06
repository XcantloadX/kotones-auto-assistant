import logging
from typing import Dict

from pydantic import BaseModel

logger = logging.getLogger(__name__)

class FileEntry(BaseModel):
    md5: str
    size: int

class PartEntry(BaseModel):
    name: str
    size: int
    md5: str

class VolumeEntry(BaseModel):
    size: int
    md5: str
    parts: list[PartEntry]

class Volumes(BaseModel):
    format: str
    part_size: int
    assets: Dict[str, VolumeEntry]

class Manifest(BaseModel):
    version: str
    files: Dict[str, FileEntry]
    volumes: Volumes | None = None

    def get_category_files(self, category: str) -> Dict[str, FileEntry]:
        """返回指定分类的文件列表，key 为文件名（不含前缀）"""
        prefix = category + '/'
        return {
            k[len(prefix):]: v
            for k, v in self.files.items()
            if k.startswith(prefix)
        }

    def volumes_for(self, key: str) -> VolumeEntry | None:
        """volumes 缺席、格式未知或该资产未分卷时返回 None。"""
        if self.volumes is None:
            return None
        if self.volumes.format != "parts/1":
            logger.warning("未知的分卷格式 %s，按未分卷处理", self.volumes.format)
            return None
        return self.volumes.assets.get(key)

def parse(data: bytes | str) -> Manifest:
    return Manifest.model_validate_json(data)

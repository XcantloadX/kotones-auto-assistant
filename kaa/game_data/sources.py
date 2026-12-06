from __future__ import annotations

from dataclasses import dataclass

import requests

CNB_WEB = "https://cnb.cool"
CNB_API = "https://api.cnb.cool"
CNB_SLUG = "kotonebot/kbot-apps/kaa-game-data"
CNB_ACCEPT = "application/vnd.cnb.web+json"
CNB_PART_LIMIT = 67108864
CNB_PART_SIZE = 62914560
GITHUB_MIRROR = "https://mirror.1ichika.de"
GH_RELEASE_SUB = "kotonebot/kaa-game-data/releases/latest/download"

_session = requests.Session()
_session.trust_env = False


@dataclass(frozen=True)
class RemoteAsset:
    name: str
    size: int


@dataclass
class Probe:
    tag: str
    assets: dict[str, RemoteAsset]


class ReleaseSource:
    name: str
    supports_volumes: bool

    def url(self, filename: str) -> str:
        raise NotImplementedError

    def probe(self) -> Probe:
        raise NotImplementedError


class CnbSource(ReleaseSource):
    name = "cnb"
    supports_volumes = True

    def __init__(self, slug: str = CNB_SLUG) -> None:
        self._slug = slug
        self._tag: str | None = None

    def probe(self) -> Probe:
        resp = _session.get(
            f"{CNB_WEB}/{self._slug}/-/releases/latest",
            headers={"accept": CNB_ACCEPT},
            timeout=(5, 10),
        )
        if resp.status_code != 200:
            raise RuntimeError(f"CNB probe failed: HTTP {resp.status_code}")
        body = resp.json()
        if body.get("is_draft") or body.get("is_prerelease"):
            raise RuntimeError("CNB latest release is draft or prerelease")
        tag = body["tag_ref"].removeprefix("refs/tags/")
        assets = {
            a["name"]: RemoteAsset(
                name=a["name"],
                size=int(a.get("size_in_byte") or a.get("size") or 0),
            )
            for a in body.get("assets", [])
        }
        self._tag = tag
        return Probe(tag=tag, assets=assets)

    def url(self, filename: str) -> str:
        if self._tag is None:
            raise RuntimeError("probe() 未成功，无法构造 URL")
        return f"{CNB_WEB}/{self._slug}/-/releases/download/{self._tag}/{filename}"


class MirrorSource(ReleaseSource):
    name = "mirror"
    supports_volumes = False

    def url(self, filename: str) -> str:
        return f"{GITHUB_MIRROR}/https://github.com/{GH_RELEASE_SUB}/{filename}"

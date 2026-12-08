"""T147 回歸:`ObjectStorage.delete_prefix` 不得使用 S3 批次刪除(DeleteObjects)。

🐛 正式環境(2026-12-08,trace 104d8986-…):後台刪除專案 500 ——
`ClientError (MissingContentMD5) when calling the DeleteObjects operation`。
botocore ≥ 1.36 對 DeleteObjects 改送 CRC32 flexible checksum、不再附 Content-MD5,
而正式環境的 MinIO(RELEASE.2024-09-13)只接受 Content-MD5,於是整批拒絕。

其他測試都用 conftest 的 `FakeStorage`,**根本沒走到真正的 `ObjectStorage`**,
所以 CI 從未抓到。這裡直接測真的 `ObjectStorage`,只把 S3 client 換成假的:
假 client 收到 `delete_objects` 就照正式環境的錯誤原樣拋出。
"""

from contextlib import asynccontextmanager

import pytest
from botocore.exceptions import ClientError

from app.storage import ObjectStorage


class _FakePaginator:
    def __init__(self, s3: "_FakeS3", page_size: int) -> None:
        self._s3 = s3
        self._page_size = page_size

    async def paginate(self, Bucket: str, Prefix: str):  # noqa: N803 — 對齊 boto3 參數名
        keys = sorted(k for k in self._s3.objects if k.startswith(Prefix))
        for i in range(0, len(keys), self._page_size):
            yield {"Contents": [{"Key": k} for k in keys[i : i + self._page_size]]}
        if not keys:
            yield {}  # 真實 S3:空前綴回一頁、沒有 Contents


class _FakeS3:
    """行為對齊正式環境 MinIO 2024-09 + botocore ≥ 1.36 的組合。"""

    def __init__(self, keys: list[str], page_size: int = 1000) -> None:
        self.objects = set(keys)
        self.page_size = page_size
        self.batch_calls = 0

    def get_paginator(self, name: str) -> _FakePaginator:
        assert name == "list_objects_v2"
        return _FakePaginator(self, self.page_size)

    async def delete_objects(self, **kwargs):
        self.batch_calls += 1
        raise ClientError(
            {
                "Error": {
                    "Code": "MissingContentMD5",
                    "Message": "Missing required header for this request: Content-Md5.",
                }
            },
            "DeleteObjects",
        )

    async def delete_object(self, Bucket: str, Key: str):  # noqa: N803
        self.objects.discard(Key)  # S3 語意:刪不存在的 key 也算成功
        return {}


def _storage_with(settings, fake: _FakeS3) -> ObjectStorage:
    storage = ObjectStorage(settings)

    @asynccontextmanager
    async def _client():
        yield fake

    storage._client = _client  # type: ignore[method-assign]
    return storage


async def test_delete_prefix_不使用批次刪除_只清掉該前綴(settings):
    keep = ["projects/other/releases/r1/a.zip", "projects/p1-not-prefix/x.bin"]
    target = [f"projects/p1/releases/r{i}/file.zip" for i in range(3)]
    fake = _FakeS3(keep + target)

    await _storage_with(settings, fake).delete_prefix("projects/p1/")

    assert fake.batch_calls == 0
    assert fake.objects == set(keep)


async def test_delete_prefix_跨多頁也全部刪掉(settings):
    # ListObjectsV2 一頁最多 1000 筆;這裡把頁大小縮小,確認每一頁都有處理,不是只刪第一頁。
    target = [f"projects/p1/releases/r/{i:04d}.bin" for i in range(7)]
    fake = _FakeS3(target, page_size=3)

    await _storage_with(settings, fake).delete_prefix("projects/p1/")

    assert fake.objects == set()


async def test_delete_prefix_前綴下沒有物件也不報錯(settings):
    fake = _FakeS3(["projects/other/a.zip"])

    await _storage_with(settings, fake).delete_prefix("projects/p1/")

    assert fake.objects == {"projects/other/a.zip"}


@pytest.mark.parametrize("prefix", ["", "projects", "projects/p1"])
async def test_delete_prefix_拒絕空的或不以斜線結尾的前綴(settings, prefix):
    # 防呆:「projects/p1」會連 projects/p10/ 一起刪;空字串會清空整個 bucket。
    fake = _FakeS3(["projects/p1/a.zip", "projects/p10/b.zip"])

    with pytest.raises(ValueError):
        await _storage_with(settings, fake).delete_prefix(prefix)

    assert fake.objects == {"projects/p1/a.zip", "projects/p10/b.zip"}

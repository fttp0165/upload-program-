"""T151:`delete_prefix` 不得依賴 S3 `DeleteObjects`。

🐛 事故:後台刪除專案 500。botocore 1.36 起 `DeleteObjects` 只送 CRC32 checksum、
不送 `Content-MD5`,而部署用的 MinIO(RELEASE.2024-09)要求 `Content-MD5`,缺了就拒收。
其餘測試用的是 conftest 的假 storage,從未碰到真的 S3 協定,所以這個錯一直沒被看到。

這裡用一個「行為像舊版 MinIO」的假 client 驅動**真的** `ObjectStorage.delete_prefix`:
它拒收沒有 ContentMD5 的 `delete_objects`,其他操作照常。
"""

from botocore.exceptions import ClientError

from app.storage import ObjectStorage


class _OldMinioClient:
    """模擬 MinIO RELEASE.2024-09:DeleteObjects 沒帶 Content-MD5 就回 400。"""

    def __init__(self, store: dict[str, bytes]) -> None:
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get_paginator(self, name: str):
        assert name == "list_objects_v2"
        store = self.store

        class _Pager:
            def paginate(self, Bucket: str, Prefix: str):  # noqa: N803 —— 照 boto3 參數名
                async def _pages():
                    # 一頁兩個,逼出分頁:確認不是只刪第一頁。
                    keys = sorted(k for k in store if k.startswith(Prefix))
                    for i in range(0, len(keys), 2):
                        yield {"Contents": [{"Key": k} for k in keys[i : i + 2]]}

                return _pages()

        return _Pager()

    async def delete_objects(self, Bucket: str, Delete: dict, **kwargs):  # noqa: N803
        if "ContentMD5" not in kwargs:
            raise ClientError(
                {"Error": {"Code": "MissingContentMD5", "Message": "Missing Content-MD5"}},
                "DeleteObjects",
            )
        for item in Delete["Objects"]:
            self.store.pop(item["Key"], None)

    async def delete_object(self, Bucket: str, Key: str):  # noqa: N803
        self.store.pop(Key, None)


def _storage_with(store: dict[str, bytes]) -> ObjectStorage:
    storage = ObjectStorage.__new__(ObjectStorage)  # 不需要真的設定,只要 _bucket 與 _client
    storage._bucket = "test"
    storage._client = lambda: _OldMinioClient(store)
    return storage


async def test_舊版MinIO拒收DeleteObjects時仍能刪光前綴():
    store = {f"projects/p1/releases/r{i}/a/f{i}.bin": b"x" for i in range(5)}
    await _storage_with(store).delete_prefix("projects/p1/")
    assert store == {}, f"前綴下還留著:{sorted(store)}"


async def test_前綴以外的物件不得被刪():
    store = {
        "projects/p1/releases/r/a/f.bin": b"x",
        "projects/p10/releases/r/a/f.bin": b"keep",  # 前綴字串相近,但不是同一個專案
        "issues/i1/att.png": b"keep",
    }
    await _storage_with(store).delete_prefix("projects/p1/")
    assert sorted(store) == ["issues/i1/att.png", "projects/p10/releases/r/a/f.bin"]

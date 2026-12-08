"""T180:專案頁與版本歷史的檔案順序 —— 執行檔最上面、說明居中、程式碼最下面。

Benny 2026-12-08 截圖指出:原本依檔名排序,程式碼常常排在第一個,
而大多數同仁要的是執行檔。順序只寫在 `queries.artifact_sort_key` 一份。
"""

from types import SimpleNamespace

from app.models import ArtifactKind, UploadStatus
from app.queries import artifact_sort_key, ready_artifacts
from tests.conftest import auth
from tests.test_source_access import BROWSER, _setup


def _a(name, kind):
    return SimpleNamespace(filename=name, kind=kind, upload_status=UploadStatus.ready)


def test_依類別排序_同類依檔名():
    release = SimpleNamespace(
        artifacts=[
            _a("AI出題提示詞_v2.2.md", ArtifactKind.source),
            _a("README.md", ArtifactKind.doc),
            _a("b-tool.zip", ArtifactKind.binary),
            _a("a-tool.zip", ArtifactKind.binary),
        ]
    )
    assert [a.filename for a in ready_artifacts(release)] == [
        "a-tool.zip",
        "b-tool.zip",
        "README.md",
        "AI出題提示詞_v2.2.md",
    ]
    assert artifact_sort_key(_a("x", ArtifactKind.binary)) < artifact_sort_key(_a("a", ArtifactKind.doc))


async def test_專案頁執行檔在最上面程式碼最下面(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="order-tool")
    body = (await client.get(f"/projects/{slug}", headers={**BROWSER, **auth(owner_token)})).text
    positions = [body.index(f"下載 {name}") for name in ("tool.bin", "readme.pdf", "src.zip")]
    assert positions == sorted(positions), positions

"""T172:把每一個前端頁面渲染成離線可開的靜態 HTML(+ 共用 CSS)。

用途:交給 UI / 視覺設計 —— 不必架伺服器、不必登入,雙擊 `index.html` 就看得到真實頁面;
同一份輸出再交給 `html_to_svg.mjs` 轉成可編輯的 SVG 線框。

做法:以**測試用的假 IdP 與 SQLite**在本機啟動 app(不連任何正式服務),透過 API 灌一組
固定假資料,再以各頁需要的身分取回 HTML,把資源路徑改成相對路徑後寫檔。

🔴 假資料全部在本檔現造,**不含任何真實個資**(憲法第三條 3)。
🔴 不改任何 app 程式碼;頁面長什麼樣完全由現有模板決定,這裡只負責「拍下來」。

用法(🖥️ WSL · 工作目錄 `~/upload-program-`):
    python tools/ui_snapshots/export_html.py            # 輸出到 docs/ui-snapshots/
    node tools/ui_snapshots/html_to_svg.mjs            # 再把每頁轉成 page.svg + preview.png
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "docs" / "ui-snapshots"
PREFIX = "/upload"
BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def _check(ok: bool, detail) -> None:
    """不用 assert:`python -O` 會整段略過 assert,灌資料失敗就會悄悄產出一份缺資料的快照。"""
    if not ok:
        raise RuntimeError(f"快照產生失敗:{detail}")


@dataclass(frozen=True)
class Page:
    """一張快照。

    folder:輸出資料夾名(前置序號決定清單順序);route:對應 web.py / issues.py 的路由樣式
    (守門測試用它比對「有沒有漏頁」);who:以誰的身分看;title:清單上的中文名稱;
    expect:預期的 HTTP 狀態碼。實際網址在灌完資料後才知道(含 id),由 `_paths()` 決定。
    """

    folder: str
    route: str
    who: str
    title: str
    expect: int = 200
    # T181:專案管理區平常收合(<details>)。給設計看的快照另出一頁全部展開,
    # 否則收合裡的表單在 SVG 裡完全看不到。
    open_settings: bool = False


# 🔴 頁面清單是唯一的真相:`tests/test_ui_snapshots_manifest.py` 會掃 web.py / issues.py
# 的 GET 頁面路由,新增頁面而這裡沒跟上就紅 —— 交給設計的清單不能悄悄缺頁。
PAGES: list[Page] = [
    Page("01-home", "/", "owner", "首頁(已登入)"),
    Page("02-project", "/projects/{slug}", "owner", "專案頁(擁有者視角)"),
    Page("03-project-viewer", "/projects/{slug}", "viewer", "專案頁(一般成員視角)"),
    Page("04-project-new", "/projects/new", "owner", "建立專案"),
    Page("05-project-access", "/projects/{slug}/access", "owner", "程式碼下載申請(作者)"),
    Page("06-releases", "/projects/{slug}/releases", "owner", "版本歷史"),
    Page("07-release-new", "/projects/{slug}/releases/new", "owner", "建立版本"),
    Page("08-upload", "/releases/{release_id}/upload", "owner", "上傳檔案(草稿)"),
    Page("09-upload-pending", "/releases/{release_id}/upload", "owner", "上傳檔案(待審核)"),
    Page("10-help", "/help", "owner", "使用教學"),
    Page("11-pending", "/pending", "pending", "待開通指引"),
    Page("12-issues", "/issues", "viewer", "問題回報清單"),
    Page("13-issue-new", "/issues/new", "viewer", "回報問題"),
    Page("14-issue-detail", "/issues/{issue_id}", "viewer", "問題回報詳情"),
    Page("15-admin", "/admin", "admin", "管理後台:總覽"),
    Page("16-admin-users", "/admin/users", "admin", "管理後台:使用者"),
    Page("17-admin-reviews", "/admin/reviews", "admin", "管理後台:待審核的版本"),
    Page("18-admin-projects", "/admin/projects", "admin", "管理後台:專案"),
    Page("19-admin-audit", "/admin/audit", "admin", "管理後台:稽核紀錄"),
    Page("20-error-404", "(錯誤頁)", "owner", "錯誤頁(找不到)", expect=404),
    # T175:非成員看專案頁才會有「程式碼下載申請」表單(成員自動可下載程式碼)
    Page("21-project-outsider", "/projects/{slug}", "outsider", "專案頁(非成員視角)"),
    # T181:同一頁,但「專案管理」三格全部展開(畫面上要點開才看得到)
    Page("22-project-manage", "/projects/{slug}", "owner", "專案頁(專案管理展開)", open_settings=True),
    # T204:稽核員(與管理員)看的登入紀錄
    Page("23-audit-logins", "/audit/logins", "admin", "稽核:使用者登入紀錄"),
]

# 假身分:sub → 顯示名稱。🔴 全部是虛構的人名。
PEOPLE = {
    "owner": ("ui-owner", "陳大文"),
    "maintainer": ("ui-maintainer", "黃志明"),
    "viewer": ("ui-viewer", "林小美"),
    "admin": ("ui-admin", "平台管理員"),
    "pending": ("ui-pending", "張新人"),
    "outsider": ("ui-outsider", "吳其他"),
}

ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 4096
SOURCE_ZIP = b"PK\x03\x04" + b"\x00" * 2048
DOC_PDF = b"%PDF-1.4\n" + b"\x00" * 1024


async def _seed(client, app, oidc) -> dict:
    """灌假資料,回傳之後組網址要用的 id。全部走真實 API,不直接塞資料庫狀態
    (與 conftest.publish_and_approve 同一個理由:手塞的狀態不保證系統真的走得到)。"""
    from app.models import UserStatus
    from tests.conftest import auth, make_user

    tokens = {}
    users = {}
    for role, (sub, name) in PEOPLE.items():
        user = await make_user(
            app,
            sub,
            status=UserStatus.pending if role == "pending" else UserStatus.active,
            admin=role == "admin",
        )
        async with app.state.sessionmaker() as session:
            obj = await session.get(type(user), user.id)
            obj.display_name_cache = name
            await session.commit()
        users[role] = user
        # T195:假單位代碼,讓使用者頁快照看得到「單位」那一列(DEMO = 假資料,非真實組織)。
        tokens[role] = oidc.issue(sub, groups=[f"/org/DEMO/{role}"])

    owner = auth(tokens["owner"])

    async def post(path, json, headers=owner, expect=(200, 201)):
        resp = await client.post(path, json=json, headers=headers)
        _check(resp.status_code in expect, (path, resp.status_code, resp.text))
        return resp.json()

    await post(
        "/v1/projects",
        {
            "slug": "image-toolkit",
            "name": "影像處理工具組",
            "summary": "批次轉檔、裁切與浮水印的小工具。支援 PNG / JPG / TIFF,可用命令列或拖放執行。",
            "visibility": "internal",
        },
    )
    await post(
        "/v1/projects",
        {"slug": "report-gen", "name": "測試報告產生器", "summary": "把量測資料轉成制式報告。"},
    )
    await client.put("/v1/projects/image-toolkit/tags", json={"tags": ["影像", "批次"]}, headers=owner)
    for role in ("maintainer", "viewer"):
        resp = await client.put(
            "/v1/projects/image-toolkit/members",
            json={"user_id": str(users[role].id), "role": role},
            headers=owner,
        )
        _check(resp.status_code == 200, resp.text)

    async def release(slug, version, notes, files, state):
        rel = await post(f"/v1/projects/{slug}/releases", {"version": version, "notes": notes})
        for name, kind, body in files:
            up = await client.put(
                f"/v1/releases/{rel['id']}/artifacts/{name}?kind={kind}", content=body, headers=owner
            )
            _check(up.status_code == 201, up.text)
        if state in ("pending_review", "published"):
            await post(f"/v1/releases/{rel['id']}/publish", None)
        if state == "published":
            await post(f"/v1/releases/{rel['id']}/approve", None, headers=auth(tokens["admin"]))
        return rel["id"]

    full = [
        ("image-toolkit.exe", "binary", ELF),
        ("image-toolkit-src.zip", "source", SOURCE_ZIP),
        ("使用說明.pdf", "doc", DOC_PDF),
    ]
    await release("image-toolkit", "v1.0.0", "首版:批次轉檔與裁切。", full, "published")
    await release("report-gen", "v2.3.1", "修正表格跨頁。", full, "published")
    pending_id = await release(
        "image-toolkit", "v1.1.0", "新增浮水印;修正 TIFF 色彩。", full, "pending_review"
    )
    draft_id = await release(
        "image-toolkit", "v1.2.0", "草稿:正在整理批次模式。", full[:1] + full[2:], "draft"
    )

    for role, body in (
        ("viewer", "請問有支援 HEIC 嗎?手機照片很多是這個格式。"),
        ("owner", "目前還沒有,已列入下一版的待辦。"),
    ):
        await post(
            "/v1/projects/image-toolkit/comments", {"body_markdown": body}, headers=auth(tokens[role])
        )

    # 程式碼下載申請:viewer 提出,作者頁會看到待處理的一筆
    resp = await client.post(
        "/projects/image-toolkit/access/request",
        data={"reason": "想參考批次轉檔的寫法,用在內部報表工具。"},
        headers={**BROWSER, **auth(tokens["viewer"])},
        follow_redirects=False,
    )
    _check(resp.status_code in (302, 303), resp.text)

    # 問題回報 + 管理員回覆
    resp = await client.post(
        "/issues/new",
        data={
            "title": "上傳 400 MB 的檔案時進度條停在 99%",
            "body_markdown": "重現步驟:\n\n1. 進入上傳頁\n2. 選一個 400 MB 的執行檔\n3. 進度到 99% 後停住約 2 分鐘",
            "page_url": f"{PREFIX}/releases/{draft_id}/upload",
        },
        headers={**BROWSER, **auth(tokens["viewer"])},
        follow_redirects=False,
    )
    _check(resp.status_code in (302, 303), resp.text)
    issue_id = resp.headers["location"].rstrip("/").split("/")[-1]
    resp = await client.post(
        f"/issues/{issue_id}/comments",
        data={"body_markdown": "收到,伺服器端在計算 SHA-256,大檔需要一點時間,下一版會加上「處理中」提示。"},
        headers={**BROWSER, **auth(tokens["admin"])},
        follow_redirects=False,
    )
    _check(resp.status_code in (302, 303), resp.text)

    return {"tokens": tokens, "draft_id": draft_id, "pending_id": pending_id, "issue_id": issue_id}


def _paths(ids: dict) -> dict[str, str]:
    """資料夾 → 實際要取的網址(灌完資料才知道 id)。"""
    concrete = {
        "/projects/{slug}": "/projects/image-toolkit",
        "/projects/{slug}/access": "/projects/image-toolkit/access",
        "/projects/{slug}/releases": "/projects/image-toolkit/releases",
        "/projects/{slug}/releases/new": "/projects/image-toolkit/releases/new",
        "/issues/{issue_id}": f"/issues/{ids['issue_id']}",
        "(錯誤頁)": "/projects/no-such-project",
    }
    out = {}
    for page in PAGES:
        if page.folder == "08-upload":
            out[page.folder] = f"/releases/{ids['draft_id']}/upload"
        elif page.folder == "09-upload-pending":
            out[page.folder] = f"/releases/{ids['pending_id']}/upload"
        else:
            out[page.folder] = concrete.get(page.route, page.route)
    return out


def _rewrite(html: str, paths: dict[str, str]) -> str:
    """把線上網址改成快照之間的相對連結,讓靜態檔可以互相點。

    - `/upload/static/...` → `../assets/...`(共用的 CSS 與圖)
    - 指向其他快照頁的連結 → `../<資料夾>/index.html`
    - 其他站內連結 → `#`(保留原網址在 `data-href`,設計看得出它原本要去哪)
    - `<script>` 移除:靜態快照沒有伺服器,JS 只會報錯;頁面外觀不依賴它
    """
    by_path = {}
    for folder, path in paths.items():
        by_path.setdefault(path, folder)

    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.DOTALL)
    html = html.replace(f'"{PREFIX}/static/', '"../assets/')
    # T184:線上網址帶 `?v=<版本>` 防快取;離線快照是檔案,查詢字串沒有意義,拿掉。
    html = re.sub(r'("\.\./assets/[^"?]+)\?v=[^"]*"', r'\1"', html)

    def link(m: re.Match) -> str:
        attr, url = m.group(1), m.group(2)
        path = url[len(PREFIX):] or "/"
        bare = path.split("?")[0].split("#")[0] or "/"
        if bare in by_path:
            return f'{attr}="../{by_path[bare]}/index.html"'
        return f'{attr}="#" data-href="{url}"'

    html = re.sub(rf'(href|action)="({re.escape(PREFIX)}(?:/[^"]*)?)"', link, html)
    return html


async def main() -> None:
    from httpx import ASGITransport, AsyncClient

    from app.config import Settings
    from app.db import Base
    from app.main import create_app
    from tests.conftest import TEST_CLIENT_ID, TEST_ISSUER, FakeOidc, FakeStorage, auth

    tmp = Path(tempfile.mkdtemp(prefix="ui-snapshots-"))
    settings = Settings(
        public_base_url="https://catsapp.example.test",
        api_prefix=PREFIX,
        database_url=f"sqlite+aiosqlite:///{tmp}/snap.db",
        oidc_issuer=TEST_ISSUER,
        oidc_client_id=TEST_CLIENT_ID,
        oidc_client_secret="not-a-real-secret",  # noqa: S106 —— 本機假 IdP,不是真密鑰
        session_secret="not-a-real-session-secret",  # noqa: S106 —— 本機暫存,用完即刪
        s3_endpoint_url="http://minio.invalid:9000",
        s3_bucket="snapshots",
        s3_access_key="x",
        s3_secret_key="x",  # noqa: S106 —— 假物件儲存,不連線
        session_cookie_secure=False,
    )
    app = create_app(settings)
    oidc = FakeOidc()
    app.state.oidc = oidc
    app.state.storage = FakeStorage(settings.magic_sniff_bytes)
    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://snap") as client:
            ids = await _seed(client, app, oidc)
            paths = _paths(ids)

            # 只清掉產生出來的東西(各頁資料夾與 assets);README.md 是手寫的說明,不能跟著刪。
            OUT.mkdir(parents=True, exist_ok=True)
            for old in OUT.iterdir():
                if old.is_dir():
                    shutil.rmtree(old)
            (OUT / "assets").mkdir()
            # 比對用截圖只放進 zip,不進版控(每次重產都會變、體積大)。整個資料夾會重建,所以每次重寫。
            (OUT / ".gitignore").write_text(
                "# 比對用截圖:由 html_to_svg.mjs 產生,只放進交付的 zip,不進版控\npreview.png\n",
                encoding="utf-8",
            )
            static = ROOT / "app" / "static"
            for item in static.rglob("*"):
                if item.is_file() and item.suffix in (".css", ".png", ".svg", ".ico", ".woff", ".woff2"):
                    dest = OUT / "assets" / item.relative_to(static)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dest)

            for page in PAGES:
                headers = dict(BROWSER)
                if page.who != "anonymous":
                    headers.update(auth(ids["tokens"][page.who]))
                resp = await client.get(paths[page.folder], headers=headers, follow_redirects=False)
                _check(resp.status_code == page.expect, (page.folder, resp.status_code, resp.text[:300]))
                folder = OUT / page.folder
                folder.mkdir()
                html = _rewrite(resp.text, paths)
                if page.open_settings:
                    html = html.replace('<details class="project-setting">', '<details class="project-setting" open>')
                (folder / "index.html").write_text(html, encoding="utf-8")
                print(f"✅ {page.folder:<22} {paths[page.folder]}")
    finally:
        await app.state.engine.dispose()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())

"""T181:專案頁依設計稿改版(計畫書《計畫_專案頁改版_依設計稿_T181》)。

版面本身靠頁面快照與 check_svg / check_tour 檢查;這裡釘住**改版不得改掉的東西**:
權限界線、收合區在該展開時展開、掃毒狀態不被收起來、「最新版本 → 專案資訊」的順序。
"""

import re

from tests.conftest import auth, make_user
from tests.test_source_access import BROWSER, _setup


async def _page(client, slug, token, query=""):
    resp = await client.get(f"/projects/{slug}{query}", headers={**BROWSER, **auth(token)})
    assert resp.status_code == 200, resp.text
    return resp.text


async def _add(client, owner_token, slug, user, role):
    r = await client.put(
        f"/v1/projects/{slug}/members", json={"user_id": str(user.id), "role": role}, headers=auth(owner_token)
    )
    assert r.status_code in (200, 201), r.text


def _settings(body):
    return re.findall(r"<summary><span><strong>([^<]+)</strong>", body)


async def test_兩欄版面_最新版本在專案資訊之前(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="rd-layout")
    body = await _page(client, slug, owner_token)
    for cls in ("project-detail-heading", "project-detail-grid", "project-release-panel", "project-detail-side"):
        assert f'class="{cls}' in body or f" {cls}" in body, cls
    assert body.index("project-release-panel") < body.index("project-facts"), "Q8:下載優先"


async def test_專案管理依權限顯示(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="rd-perm")
    maint = await make_user(app, "rd-maint")
    viewer = await make_user(app, "rd-viewer")
    await _add(client, owner_token, slug, maint, "maintainer")
    await _add(client, owner_token, slug, viewer, "viewer")

    assert _settings(await _page(client, slug, owner_token)) == ["編輯專案", "查看權限與成員", "程式碼下載"]
    assert _settings(await _page(client, slug, oidc.issue("rd-maint"))) == ["編輯專案"]
    viewer_body = await _page(client, slug, oidc.issue("rd-viewer"))
    assert _settings(viewer_body) == []
    assert 'id="project-management"' not in viewer_body
    assert "project-manage-jump" not in viewer_body, "沒有管理區就不該有捷徑"


async def test_搜尋成員後該格自動展開(client, app, oidc, storage):
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="rd-open")
    closed = await _page(client, slug, owner_token)
    assert '<details class="project-setting" open>' not in closed, "平常全部收合"
    body = await _page(client, slug, owner_token, "?member_q=someone")
    opened = re.search(r'<details class="project-setting" open>\s*<summary><span><strong>([^<]+)', body)
    assert opened and opened.group(1) == "查看權限與成員"


async def test_檔案列不顯示掃毒狀態_校驗碼在檔案資訊(client, app, oidc, storage):
    """T206:「未掃描」徽章拿掉(🔴 需求變更改測試,原本要求它在第一眼看得到);SHA-256 照舊。"""
    _, owner_token, slug, _, _ = await _setup(client, app, oidc, slug="rd-scan")
    body = await _page(client, slug, owner_token)
    for item in re.findall(r'<li class="project-file">(.*?)</li>', body, re.DOTALL):
        assert "未掃描" not in item and "掃毒" not in item
        assert "SHA-256" in item.split("<details", 1)[1]

"""T187:寄信對齊公司 relay 的三條規則。

Benny 2026-12-09 提供平台共用 SMTP 設定與三條實測教訓 —— 三種狀況寄信程式都會顯示成功,
但收件人收不到:

1. From 加顯示名稱 → Exchange 靜默丟棄(2026-07-27 實測)
2. HELO 不是 FQDN(容器預設 hostname 是亂碼)→ 丟棄;🔴 不得為此改容器 hostname
3. 250 Queued 不等於送達 → 要實寄一封確認

本檔釘住 1、2 在程式裡不可能再發生,以及 3 的工具存在且會說實話。
"""

import pytest

from app.config import Settings
from app.mailer import Mailer
from tests.conftest import auth, make_user

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def _settings(settings: Settings, **kw) -> Settings:
    base = dict(
        mail_enabled=True,
        smtp_host="smtp.sporton.com.tw",
        smtp_port=25,
        mail_from="cats@sporton.com.tw",
        smtp_helo_name="cats-portal.sporton.com.tw",
    )
    base.update(kw)
    return settings.model_copy(update=base)


class _FakeSMTP:
    """記下 smtplib.SMTP 被怎麼建、寄了什麼。"""

    calls: list = []

    def __init__(self, host, port, local_hostname=None, timeout=None):
        _FakeSMTP.calls.append({"host": host, "port": port, "local_hostname": local_hostname})
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, message):
        _FakeSMTP.calls[-1]["message"] = message
        return {}


@pytest.fixture
def fake_smtp(monkeypatch):
    _FakeSMTP.calls = []
    monkeypatch.setattr("app.mailer.smtplib.SMTP", _FakeSMTP)
    return _FakeSMTP


def test_HELO用設定的FQDN而不是容器hostname(settings, fake_smtp):
    assert Mailer(_settings(settings)).send("someone@example.test", "主旨", "內文")
    (call,) = fake_smtp.calls
    assert call["local_hostname"] == "cats-portal.sporton.com.tw"
    assert (call["host"], call["port"]) == ("smtp.sporton.com.tw", 25)


def test_From是純地址且信件有Date與MessageID(settings, fake_smtp):
    Mailer(_settings(settings)).send("someone@example.test", "主旨", "內文")
    message = fake_smtp.calls[0]["message"]
    assert message["From"] == "cats@sporton.com.tw"
    assert message["Date"], "smtplib 不會自動加 Date;缺了容易被當垃圾信"
    assert message["Message-ID"] and message["Message-ID"].endswith("@cats-portal.sporton.com.tw>")


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"smtp_helo_name": ""}, "SMTP_HELO_NAME"),
        ({"smtp_helo_name": "a1b2c3d4e5f6"}, "SMTP_HELO_NAME"),  # 容器亂碼 hostname 的樣子
        ({"mail_from": "CATS 平台 <cats@sporton.com.tw>"}, "MAIL_FROM"),
        ({"mail_from": "CATS <cats@sporton.com.tw>"}, "MAIL_FROM"),
        ({"mail_from": "not-an-address"}, "MAIL_FROM"),
        ({"smtp_host": ""}, "SMTP_HOST"),
    ],
)
def test_設定會讓信被丟掉時不啟用並說明原因(settings, fake_smtp, kw, reason):
    mailer = Mailer(_settings(settings, **kw))
    assert mailer.enabled is False
    assert reason in mailer.problem
    assert mailer.send("someone@example.test", "主旨", "內文") is False
    assert fake_smtp.calls == [], "設定有問題就一封都不送 —— 送出去也只是被靜默丟掉"


def test_MAIL_ENABLED為false時不算設定問題(settings):
    mailer = Mailer(_settings(settings, mail_enabled=False))
    assert mailer.enabled is False and mailer.problem == ""


def test_正確設定時啟用(settings):
    mailer = Mailer(_settings(settings))
    assert mailer.enabled is True and mailer.problem == ""


def test_預設寄件者是平台在用的純地址():
    assert Settings.model_fields["mail_from"].default == "cats@sporton.com.tw"
    assert Settings.model_fields["smtp_helo_name"].default == ""


async def test_管理總覽顯示設定問題(client, app, oidc):
    app.state.mailer = Mailer(_settings(app.state.settings, smtp_helo_name=""))
    await make_user(app, "adm-relay", admin=True)
    body = (await client.get("/admin", headers={**BROWSER, **auth(oidc.issue("adm-relay"))})).text
    assert "未開啟" in body and "SMTP_HELO_NAME" in body


def test_實寄工具印出伺服器回應並提醒去收件匣確認(settings, fake_smtp, capsys):
    from app.mailcheck import run

    code = run(_settings(settings), "someone@example.test")
    out = capsys.readouterr().out
    assert code == 0
    assert fake_smtp.calls[0]["local_hostname"] == "cats-portal.sporton.com.tw"
    assert "收件匣" in out, "250 不代表送達 —— 工具必須明講要去收件匣確認"


def test_實寄工具在設定有問題時直接說原因(settings, fake_smtp, capsys):
    from app.mailcheck import run

    code = run(_settings(settings, mail_from="CATS <cats@sporton.com.tw>"), "someone@example.test")
    assert code != 0
    assert "MAIL_FROM" in capsys.readouterr().out
    assert fake_smtp.calls == []

"""寄信(T99 問題回報 / T177 申請通知)。

🔴 **不引入任何相依** —— `smtplib` / `email` 都是標準庫,比照本專案自寫
`markdown_lite` 而不引入 markdown + 消毒器兩個相依的前例。

🔴 **預設關閉**(`MAIL_ENABLED=false`):沒設好 SMTP 就完全不寄,
而不是每次有人回報就在 log 裡噴一次錯 —— 那種噪音會讓真的錯誤被忽略。

🔴 **寄信失敗不得阻斷業務流程**(Benny 2026-08-25 裁示 + 契約 §4.2a L1b 第 16 條):
呼叫端在**回應之後**(FastAPI `BackgroundTasks`)才寄,而本模組的 `send()` 只回 True/False,不拋。

🔴 **收件地址不得進 log**(L1b 第 5 條):log 只記「寄了幾封、失敗的例外型別」。

T187:對齊公司 relay(smtp.sporton.com.tw)的實測規則 —— 下列兩種狀況寄信程式都會
「顯示成功」,但 Exchange 會**靜默丟棄**,收件人永遠收不到:
1. From 帶顯示名稱(`CATS 平台 <cats@…>`)→ 只接受純地址
2. HELO 不是 FQDN(容器預設 hostname 是亂碼)→ 以 `SMTP_HELO_NAME` 帶入 `local_hostname`;
   🔴 不改容器 hostname(2026-07-29 曾因此讓全平台 443 掛掉)
設定會導致上述狀況時 `enabled` 為 False、`problem` 說明原因(管理總覽顯示),**一封都不送**:
送出去也只是被丟掉,而且不會有任何錯誤訊息。
第三條「250 Queued 不等於送達」靠 `python -m app.mailcheck` 實寄驗證。
"""

import logging
import re
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .config import Settings

log = logging.getLogger("mail")

# 內部 relay 也可能卡住;10 秒是「使用者早就拿到回應了,但別讓 worker 永遠佔著」的折衷。
_TIMEOUT_SECONDS = 10

# 純地址:不得有空白、角括號、引號(那些都是「顯示名稱」的寫法)。不求完整 RFC 5322,
# 只擋實測會被丟的形狀與明顯打錯的值。
_BARE_ADDRESS = re.compile(r"^[^\s<>\"@]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
# FQDN:至少兩段、每段是合法 label、最後一段是字母 TLD。容器 hostname(12 碼 hex)不含點,自然不符。
_FQDN = re.compile(r"^(?=.{4,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")


def config_problem(settings: Settings) -> str:
    """檢查 SMTP 設定會不會讓信被靜默丟棄;回傳問題說明,沒問題回空字串。

    參數:settings。回傳:人看得懂的原因(含變數名,方便對照 .env)。副作用:無。
    ⚠ 不看 `MAIL_ENABLED`:實寄工具要能在正式打開之前先驗證設定。
    """
    if not settings.smtp_host:
        return "SMTP_HOST 未設定"
    if not settings.smtp_helo_name:
        return "SMTP_HELO_NAME 未設定(必須是正式網域名稱,否則信會被公司郵件伺服器丟棄)"
    if not _FQDN.match(settings.smtp_helo_name):
        return "SMTP_HELO_NAME 不是正式網域名稱(FQDN),信會被公司郵件伺服器丟棄"
    if not _BARE_ADDRESS.match(settings.mail_from or ""):
        return "MAIL_FROM 必須是純信箱位址(不可加顯示名稱),否則信會被公司郵件伺服器丟棄"
    return ""


class Mailer:
    """SMTP 寄件者。以物件掛在 `app.state.mailer`,測試才能換成替身。

    參數:settings(讀 `mail_enabled` / `smtp_host` / `smtp_port` / `mail_from` / `smtp_helo_name`)。
    副作用:`send()` 連線到 SMTP relay。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def problem(self) -> str:
        """開了 `MAIL_ENABLED` 但設定會讓信被丟時的原因;沒開或沒問題時為空字串。"""
        if not self._settings.mail_enabled:
            return ""
        return config_problem(self._settings)

    @property
    def enabled(self) -> bool:
        """明確開啟且設定不會讓信被靜默丟棄,才算啟用(不要半開)。"""
        return bool(self._settings.mail_enabled) and not config_problem(self._settings)

    def send(self, to: str, subject: str, body: str) -> bool:
        """寄一封純文字信;回傳是否成功。**絕不拋例外。**

        參數:to 單一收件地址、subject、body(純文字)。
        回傳:True 成功(= 伺服器收下;⚠ 不等於送達)/ False 失敗或未啟用。副作用:SMTP 連線。

        🔴 一次一個收件人,不用 To 塞多人:管理員彼此看得到對方的信箱是
        沒必要的外洩面(L1b 的精神是「拿來投遞,不拿來給人看」)。
        """
        if not self.enabled:
            return False
        return deliver(self._settings, to, subject, body) is not None


def deliver(settings: Settings, to: str, subject: str, body: str) -> dict | None:
    """實際連線寄出一封信。回傳 `send_message` 的拒收清單(空 dict = 全部收下);失敗回 None。

    參數:settings、to、subject、body。副作用:SMTP 連線。**不檢查 `MAIL_ENABLED`**(呼叫端負責)。
    """
    message = EmailMessage()
    message["From"] = settings.mail_from  # 🔴 純地址,見 config_problem()
    message["To"] = to
    message["Subject"] = subject
    # T187:smtplib 不會自動加這兩個標頭;缺 Date / Message-ID 的信容易被判成垃圾信。
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=settings.smtp_helo_name)
    message.set_content(body)

    try:
        # 公司內部 relay:不需帳密、不用 TLS(Benny 2026-08-25 裁示;2026-12-09 平台設定同)。
        # 🔴 local_hostname = HELO 名稱(FQDN);不帶的話 smtplib 用容器 hostname,信會被丟。
        with smtplib.SMTP(
            settings.smtp_host,
            settings.smtp_port,
            local_hostname=settings.smtp_helo_name,
            timeout=_TIMEOUT_SECONDS,
        ) as smtp:
            return smtp.send_message(message)
    except Exception as exc:
        # 🔴 只記例外型別,不記地址、不記內容。
        log.warning("寄信失敗", extra={"error": type(exc).__name__})
        return None

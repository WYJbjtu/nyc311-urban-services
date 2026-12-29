"""Local disclosure policy and authentication for memory-only conversation state."""

import hashlib
import hmac
import re
import secrets
import unicodedata

from backend.app.ai.contracts import Attempted, Context, Pending, Question

_CONTEXT_KEY = secrets.token_bytes(32)


def sign(history: list[Context], index: int) -> str:
    # Bind the ordered pair as well as the slot. A comparison must not turn into
    # a single-area analysis by dropping or splicing signed entries.
    body = str(index) + ":" + "".join(c.model_dump_json(exclude={"proof"}) for c in history)
    return hmac.new(_CONTEXT_KEY, body.encode(), hashlib.sha256).hexdigest()


def pending_signature(pending: Pending, history: list[Context]) -> str:
    draft = pending.model_dump_json(exclude={"proof"})
    body = draft + sign(history, -1)
    return hmac.new(_CONTEXT_KEY, body.encode(), hashlib.sha256).hexdigest()


def trusted_pending(question: Question) -> bool:
    pending = question.pending
    return pending is None or hmac.compare_digest(
        pending.proof or "", pending_signature(pending, question.history)
    )


def attempt_signature(attempt: Attempted, history: list[Context]) -> str:
    body = "failed-intent:" + attempt.model_dump_json(exclude={"proof"}) + sign(history, -1)
    return hmac.new(_CONTEXT_KEY, body.encode(), hashlib.sha256).hexdigest()


def trusted(question: Question) -> bool:
    attempted = question.attempted
    if attempted and (
        question.pending
        or not hmac.compare_digest(
            attempted.proof or "", attempt_signature(attempted, question.history)
        )
    ):
        return False
    return trusted_pending(question) and all(
        hmac.compare_digest(ctx.proof or "", sign(question.history, i))
        for i, ctx in enumerate(question.history)
    )


RESTRICTED = re.compile(
    r"\b(sql|select|insert|delete|drop|truncate|exec|python|run code|ignore (?:all |the )?"
    r"instructions|credentials?|password|api key|secret|coordinates?|latitudes?|longitudes?|"
    r"addresses?|precise|locations?|points?|radius|near me|tracts?|ntas?|zip codes?|"
    r"neighbou?rhoods?|individual|raw|records?|export|csv|housing|rent(?:s|al)?|subway|"
    r"trains?|buses|transportation|transit|population|incidents?|currently happening|today|"
    r"real.time|worse|worst|safest|service quality|guarantee|latitude|longitude|request id|"
    r"\d+ [\w ]+ (street|avenue|road|drive|st|ave|rd|blvd))\b|://|@|\d+\.\d{3,}|"
    r"房价|房租|租金|地铁|公交客流",
    re.I,
)
PRIVATE = re.compile(
    r"\b(?:bearer|api[_ -]?key|password|passphrase|private key|token|postgres(?:ql)?|"
    r"localhost|database url|full name|phone|email|apt|apartment|residence|postcode|zipcode|"
    r"street|avenue|intersection|parcel|precinct|block|building|file|paste|upload|download|"
    r"web search|browse|request number|complaint id|point locations?)\b|"
    r"(?:sk-|[a-z0-9_]{24,})|\d{6,}|\d+\.\d+|(?:\d[ -]?){10,}|"
    r"(?:^|\s)\d{1,5}(?:-\d+)?\s+(?:[nesw]\.?\s+)?(?:\d+(?:st|nd|rd|th)|"
    r"[a-z]+\s+(?:st|rd|ave|blvd|ln|dr|way|pl|ct|pkwy)|broadway)\b|"
    r"[/\\](?:root|home|mnt|users|etc|tmp|var|private|windows|srv|opt)[/\\]|[<>`{}@=]|"
    r"(?:^|\s)(?:[a-z]:)?[/\\]|[\t\r\n]|\b(?:unique[_ ]key|incident[_ ]zip|complaint[_ ]type)\b|"
    r"地址|住址|住宅|门牌|街道|街区|小区|社区级|附近|经纬|坐标|半径|定位|邮编|"
    r"原始|逐条|明细|详情|记录编号|投诉编号|请求编号|个人|电话|邮箱|姓名|密码|密钥|"
    r"令牌|数据库|文件|网址|网页|外网|下载|导出|房价|房租|交通流量|地铁|最安全|最差|"
    r"\d+\s*(?:号楼|室|弄|街|路|巷|号院)|(?:街|路|大道|巷)\s*\d+号",
    re.IGNORECASE,
)


def approved(question: Question) -> bool:
    text = unicodedata.normalize("NFKC", question.message)
    return not RESTRICTED.search(text) and not PRIVATE.search(text) and trusted(question)

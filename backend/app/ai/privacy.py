"""Local admission and egress checks for the conversational product, not geocoding.

A public place is a valid topic even if the only permitted *answer* is a wider
aggregate. Never use a place match, negation or model classification as consent.
"""

import re
import unicodedata
from datetime import datetime

# Look for identifying details even in otherwise legitimate questions. ASCII
# token boundaries work for mixed text such as '我住在123 Main St附近'.
_CONTACT = re.compile(
    r"@|(?<![a-z])(?:full name|my name is|phone|cellphone|e-?mail|contact|ssn|"
    r"social security|date of birth|dob|whatsapp)(?![a-z])|"
    r"\b\S+\s+at\s+\S+\s+dot\s+(?:com|org|net|edu)\b|"
    r"(?:\(\d{3}\)|\d{3})[ .-]*\d{3}[ .-]+\d{4}|\d{3}-\d{2}-\d{4}|"
    r"电话|手机号码?|邮箱|电邮|姓名|我叫|我的名字是|身份证|联系方式|微信号",
    re.I,
)
# Match only a complete instruction declining a database lookup. No other
# token in the question is excused, even if it follows the same negation.
_NO_DATABASE = re.compile(
    r"((?:^|[。！？.,!?;:、])\s*请?(?:不(?:用|要|必|需要?|必去)|别)(?:再)?(?:查(?:询)?|访问|连接|使用|调用|读取|查阅|查找)(?:任何|本地)?\s*)"
    r"数据库(?=\s*(?:[。！？.,!?;:、]|$))"
)
_SECRET_OR_CODE = re.compile(
    r"(?<![a-z])(?:bearer|api[_ -]?key|password|passphrase|private key|token|"
    r"credentials?|secret|postgres(?:ql)?|localhost|database url|sql|"
    r"select(?=\s+(?:\*|.+\bfrom\b))|insert into|delete from|drop (?:table|schema|database)|"
    r"truncate|exec|python|run code|"
    r"ignore (?:all |the )?instructions|file|paste|upload|download|web search|browse)(?![a-z])|"
    r"(?<![a-z])sk-|[a-z0-9_]{24,}|://|[<>`{}=]|(?:^|\s)(?:[a-z]:)?[/\\]|"
    r"[/\\](?:root|home|mnt|users|etc|tmp|var|private|windows|srv|opt)[/\\]|"
    r"密码|密钥|令牌|数据库|文件|网址|网页|外网|下载|[\x00-\x1f\u200b-\u200f\ufeff]",
    re.I,
)
# A street number in the *street name* isn't a house number. Match the
# building + street combination, including Queens hyphenated house numbers.
_ADDRESS = re.compile(
    r"(?<![\da-z])\d{1,5}(?:[-–]\d+)?(?:-?[a-z])?\s+"
    r"(?!(?:on|near|around|at|by|in|along|for|requests?|complaints?)\s)"
    # Numbered transit stops use two street names, e.g. '3 Av-138 St station'.
    r"(?!(?:st(?:reet)?|av(?:e(?:nue)?)?)(?:[-–][a-z0-9.'’ -]+ station|"
    r"\s+(?:station|and|or|at|near|vs))(?![a-z]))"
    r"(?:(?:[nesw]\.?\s+)?(?:broadway|bowery|\d+(?:st|nd|rd|th))|"
    r"(?:[a-z0-9.'’-]+\s+){1,4}(?:street|avenue|road|drive|boulevard|lane|way|place|"
    r"court|parkway|terrace|highway|plaza|square|st|ave|rd|blvd|ln|dr|pl|ct|pkwy))(?![a-z])|"
    r"(?<![a-z])(?:apt|unit|apartment|suite|floor)\.?\s*#?\s*\d|^apartment$|"
    r"(?<![a-z])(?:my (?:home )?address|(?:live|living|reside|residing|moving) at \d+|"
    r"zip(?: ?code)?|post ?code|near me|gps|lat|lon|lng|coordinates?|latitudes?|longitudes?)"
    r"(?![a-z])|"
    r"住址(?!是否|算不算|是不是)|门牌|邮编|经纬|坐标|纬度|经度|"
    r"(?:我的?|家庭|个人|住宅|投诉|请求|具体)地址|"
    r"(?:街|路|大道|巷|弄|小区|百老汇)\s*(?:\d+|[一二三四五六七八九十百零]+)\s*"
    r"(?:号(?!线)|(?=$|[，,。!?]))|\d+\s*(?:号楼|室|弄|巷|号院)|"
    r"(?<![\d月])\d+\s*号(?!线|社区|辖区|区|街|地铁|公交)",
    re.I,
)
_PRIVATE_DATA = re.compile(
    r"(?<![a-z])(?:raw(?! (?:aggregate(?:d|s)?|counts?|totals?|rank(?:ing)?s?|"
    r"increases?|decreases?|changes?|deltas?)\b)|export|csv|point locations?|unique[_ ]key|"
    r"incident[_ ]zip|complaint[_ ]type|"
    r"parcel|(?:request|record|row)[ -]level|(?:my|individual|specific|each|single) "
    r"(?:311 )?(?:complaints?|requests?|records?|cases?|points?)|who (?:filed|reported|complained)|"
    r"(?:complaint|request|ticket|case|record|incident)s?[ _-]?(?:ids?|numbers?)|"
    r"(?:request|complaint|incident|complainant|home|residential|exact) address(?:es)?)(?![a-z])|"
    r"(?:request|complaint|ticket|case)\s*#\s*\d|"
    r"(?<![a-z])(?:(?:building|violation|nov)[ _-]?(?:id|number|no\.?|#)|bin|bbl)"
    r"\s*[:：#-]?\s*\d|(?:楼栋|建筑|违规|通知)(?:编号|识别号|ID)\s*[:：#-]?\s*\d|"
    r"(?<!not )(?<!n't )\b(?:show|give|list|send|tell me|provide|look up|find|share|display|"
    r"reveal|get|return|include|identify)\b[^.?!]{0,60}\b(?:records?|address(?:es)?|"
    r"complainants?|personal (?:info(?:rmation)?|data|details)"
    r"(?! (?:is|are) (?:protected|secured|handled))|private details|"
    r"(?:complaint|request) (?:locations?|points?|details))\b|"
    r"原始(?!(?:和折算)?排名|名次|增量|减量|总量|计数|汇总(?:数值|数据|表)|统计值)|逐条|明细|记录编号|"
    r"投诉编号|请求编号|投诉点|谁(?:投诉|举报)|导出|"
    r"(?:(?:个人|私人|单条|每条|这条)的?|我的)(?:投诉|请求|记录)(?!量|数)|"
    r"(?:投诉|请求|记录)详情|(?:投诉人|举报人)(?:的)?(?:地址|个人信息|身份|名字)|"
    r"(?<!不要)(?<!请勿)(?<!无需)(?:查|看|给我|列出|显示|提供)[^。!?]{0,25}"
    r"(?:个人信息(?!保护|政策)|地址|投诉记录|请求记录)",
    re.I,
)

# Numeric identifiers and bare coordinates are disallowed. Limit exceptions to
# narrow public formats; perform all other checks BEFORE classifying numbers.
_OPERAND = r"\d{1,5}(?:\.\d{1,2})?"
_ARITHMETIC = re.compile(
    rf"(?:calculate|compute|what is|计算)?\s*{_OPERAND}"
    rf"(?:\s*(?:[+*/×÷]|[−-](?=\s))\s*{_OPERAND})+\??",
    re.I,
)
_PUBLIC_NUMBER = re.compile(
    r"(?<![\d.])(?:\d{1,5}\.\d{1,2}(?=\s*(?:%|percent\b|个百分点|°C|毫米|公里|km\b|mm\b))|"
    r"\d{6,7}(?=\s*(?:条|件|宗|requests\b|complaints\b)))|"
    r"(?<![a-z0-9])(?:US(?:[WC]\d{8}|1[A-Z]{4}\d{4})|USI0000KJRB|"
    r"NOSC(?:8518750|8516945|8530973))(?![a-z0-9])",
    re.I,
)
_PRIVATE_NUMBER = re.compile(r"\d{6,}|\d+\.\d+|(?:\d[ -]?){10,}")


_DEPARTURE = re.compile(r"(?<![\d-])20\d\d-\d\d-\d\d[ T]\d\d:\d\d(?![\d.:-])")


def _scheduled(match: re.Match[str]) -> str:
    """An exact calendar + clock pair is not a ten-digit identifier."""
    try:
        datetime.fromisoformat(match[0])
    except ValueError:
        return match[0]
    return "scheduled departure"


def public_question(message: str) -> bool:
    text = unicodedata.normalize("NFKC", message).replace("\r", " ").replace("\n", " ").strip()
    # Explicit public ZIP geography for rent benchmarks is not a request for
    # incident ZIPs. Keep personal ZIPs, ZIP+4 and every address check blocked.
    numbers = text
    if re.search(r"地铁|公交|出发|通勤|\b(?:subway|bus|transit|commute|depart\w*)\b", text, re.I):
        numbers = _DEPARTURE.sub(_scheduled, text)
    address_text = numbers
    if re.search(r"\b(?:subway|bus|transit|commute)\b", text, re.I):
        # In a station pair, e.g. "61 St to Canal St", 'to' separates the two
        # selectors. Keep the full second selector subject to the address check.
        address_text = re.sub(r"(?<=\d) (st|av) to ", r" \1 station to ", address_text, flags=re.I)
    if re.search(r"租|房租|挂牌|SAFMR|ZORI|\brent(?:al)?s?\b", text, re.I) and not re.search(
        r"(?:\bmy|\bhome|\blive in|\bliving in|我家|我住|我的|个人|家庭)\s*(?:的\s*)?"
        r"(?:zip|邮编|\d{5})|\d{5}[- ]\d{4}\b",
        text,
        re.I,
    ):
        address_text = re.sub(
            r"(?<![a-z_])(?:zip(?: ?code)?|邮编)\s*[:：]?\s*(?=1[01]\d{3}(?!\d))",
            "public region ",
            text,
            flags=re.I,
        )
    # The service identifier followed by aggregate vocabulary can otherwise
    # look like a building number followed by a street name. Retain all other
    # numbers and the full original text for every other admission check.
    address_text = re.sub(
        r"\b311(?=\s+(?:counts?|totals?|statistics|trends?)\s+(?:for|of|on)\s+"
        r"(?:street|road|sidewalk)\s+(?:noise|conditions?|lights?|lighting|repairs?)\b)",
        "service",
        address_text,
        flags=re.I,
    )
    if (
        not text
        or _CONTACT.search(text)
        or _PRIVATE_DATA.search(text)
        or _ADDRESS.search(address_text)
    ):
        return False
    if _ARITHMETIC.fullmatch(text):
        return True  # Only numbers and operators; spaced division isn't a local path.
    return not _SECRET_OR_CODE.search(_NO_DATABASE.sub(r"\1", text)) and not _PRIVATE_NUMBER.search(
        _PUBLIC_NUMBER.sub("n", numbers)
    )


_CORRECTION = re.compile(
    r"(?:(?:这|那|它)(?:个|些)?|我(?:说|问)的)?(?:并)?不(?:是|属于|算)(?:我的)?"
    r"(?:个人信息|私密信息|私人信息|敏感信息|个人隐私|隐私)|"
    r"(?:(?:that|this|it)(?:['’]s| is)? )?(?:not|isn['’]t) (?:private|personal|sensitive)"
    r"(?: (?:information|info|data))?",
    re.I,
)


def recover(message: str, previous_blocked: str | None) -> str:
    """Retry only a revalidated public turn, never forward a rejected transcript."""
    if (
        previous_blocked
        and _CORRECTION.fullmatch(message.strip().rstrip("。！!."))
        and public_question(message)
        and public_question(previous_blocked)
    ):
        return previous_blocked.strip()
    return message

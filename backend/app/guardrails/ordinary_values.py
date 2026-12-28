"""Tell text about a credential from the credential itself.

``password: str``, ``api_key = os.environ[...]``, ``비밀번호: 8자 이상``, ``?code=005930`` and
``/sk-hynix-posts-record-profit`` name a field, a rule, a public code or an article. Anything
not clearly one of those stays a secret.
"""

from __future__ import annotations

import re
from typing import Final

Span = tuple[int, int]

MASKED_VALUES: Final = frozenset({"[비밀값]", "<redacted>"})
_LONGEST_CALL: Final = 2_000
_LONGEST_NOTE: Final = 300

_CREDENTIAL_WORD: Final = re.compile(
    r"(?i:pass(?:word|wd|phrase|code)?|pwd|pw|secrets?|tokens?|credentials?|(?:api)?key)"
)
_CONFIG: Final = re.compile(
    r"(?:settings|config|cfg|conf|env|ENV|secrets|vault|\$_[A-Z]+|os\.(?:environ|getenv)"
    r"|process\.env|import\.meta\.env|Deno\.env)(?![A-Za-z_$])"
)
_OBJECT: Final = re.compile(
    r"(?:self|cls|this|req|request|ctx|context|form|data|body|payload|params|args|kwargs|options"
    r"|opts|props|state|values|user|account|creds|credentials|session|row|record|obj|app|client"
    r"|db|model)(?![A-Za-z_$])"
)
_FUNCTION: Final = re.compile(
    r"String|N?VARCHAR|Column|mapped_column|Field|SecretStr|str|getenv|input|prompt|getpass|hash"
    r"|encrypt|decrypt"
)

_NAME = r"[A-Za-z_$][A-Za-z_$]*"
_QUOTED = r"\"[^\"\r\n]*\"|'[^'\r\n]*'"
_LITERAL: Final = re.compile(r"\"([^\"\r\n]*)\"|'([^'\r\n]*)'")

_TYPE_NAME = (
    r"(?:str|string|bytes|bool|boolean|int|integer|number|object|any|unknown|varchar|char"
    r"|secretstr|secretbytes|emailstr|none|null|undefined|nil)"
)
_ONE_TYPE = (
    rf"(?:(?i:{_TYPE_NAME})(?![\w-])"
    rf"|{_NAME}(?:\.{_NAME})*(?:\[(?:[^\[\]\"'\d]|\[[^\[\]\"'\d]*\])*\]"
    rf"|<(?:[^<>\"'\d]|<[^<>\"'\d]*>)*>))\??"
)
_TYPE: Final = re.compile(rf"{_ONE_TYPE}(?:\s*\|\s*{_ONE_TYPE})*")
_TYPE_WORD: Final = re.compile(rf"(?i:\b{_TYPE_NAME}\b)")
_TYPE_NOTE: Final = re.compile(rf"\(?(?i:{_TYPE_NAME})\)?[.,]?")
_AFTER_TYPE: Final = re.compile(r"\s*(?:\Z|[(){}\[\]?:,;]|[가-힣])|\s+[|&#/-]")
_DEFAULT: Final = re.compile(r"\s*=(?!=)\s*")
_OPERATOR: Final = re.compile(r"[=>]+[ \t]*")
_OPERAND: Final = re.compile(r"(?:await|new)\s+")
_TOKEN: Final = re.compile(r"[^\s\"',;]+")
_CALL_ARGUMENT: Final = re.compile(r"[A-Za-z_][\w.]*\([^()]*\Z")
_COMMENT: Final = re.compile(r"\s(?:#|//)[^\r\n]*")
_CLOSED: Final = re.compile(r"[)\]}>\"'`,;:.!?/|]*(?:[)\]}]\.[A-Za-z_$]\S*|[-=]>\S*)?")
_BRACES: Final = re.compile(r"\{(?:[^{}]|\{[^{}]*\})*\}")

_ENV_NAME = r"[A-Z]+(?:_[A-Z]+)*(?:_\d{1,2})?"
_CREDENTIAL_LABEL = r"(?i:password|passwd|passphrase|secret|token|(?:api[-_ ]?)?key|비밀번호|값)"
_PLACEHOLDER: Final = re.compile(
    rf"\$\{{[^{{}}\"']*\}}|\$\{{\{{[^{{}}\"']*\}}\}}|\{{\{{[^{{}}\"']*\}}\}}|\$\([^()]*\)"
    rf"|\${_ENV_NAME}|%[A-Z]+(?:_[A-Z]+)*%|%s|%\([A-Za-z_]+\)s|\?"
    rf"|<(?=[^<>]*{_CREDENTIAL_LABEL})[A-Za-z_\- 가-힣]*>"
    rf"|(?i:your)(?:[-_ ][A-Za-z]+)*[-_ ]{_CREDENTIAL_LABEL}(?:[-_ ]here)?"
    r"|(?=[A-Z_]*(?:KEY|PASS|PWD|SECRET|TOKEN|CRED))[A-Z]+(?:_[A-Z]+)+"
)
_BOUND: Final = re.compile(r":[a-z]+(?:_[a-z]+)*")
_STATUS: Final = re.compile(
    r"(?i:required|optional|true|false|n/a|tbd|todo)(?:\s*[(),.;].*)?", re.DOTALL
)
_RULE: Final = re.compile(
    r"(?i:(?:must|should|needs?|has|have)\b|at\s+(?:least|most)\b|min(?:imum)?\b|max(?:imum)?\b"
    r"|between\b|up\s+to\b|\d{1,3}(?:\s*[-~–]\s*\d{1,3})?\s+(?=[a-z]))"
    r".*\b(?i:characters?|chars?|letters?|digits?|numbers?|symbols?|words?|long|length)\b.*",
    re.DOTALL,
)

_COUNT: Final = re.compile(
    r"(?<!\d)\d{1,3}(?:\s*[~\-–]\s*\d{1,3})?\s*(?:자리|글자|자|일|개월|회|년|주|개)[가-힣]*"
)
_KOREAN_WORD: Final = re.compile(r"[\"'“”‘’(\[]*[가-힣]+[\"'“”‘’)\].,?!~…:·]*")
_NOTE_WORD: Final = re.compile(
    r"[\"'“”‘’(\[]*(?:(?:변경|재설정|초기화|확인|참고|문의|동일|별도|필수|선택|생략|발급|입력|공유|요청)"
    r"(?:함|됨|중|완료|필요|예정|요망|불가|가능|하세요|바랍니다|했습니다|합니다|됩니다|했어요|해요)?"
    r"|없음|없어요|없습니다|있음|있습니다|비공개|미정|미설정|개수)[\"'“”‘’)\].,!~…]*"
    r"|(?:뭐|무엇|어떻게|왜|어디|언제|누구|몇|얼마|잊|기억|모르|아시|바꾸|변경|있|없|되|필요)\S*[?？][\"'”’)\]]*"
)
_NOTE_TERMS = (
    r"변경|바꾸|재설정|초기화|설정|확인|참고|문의|규정|정책|규칙|기준|등록|방법|어떻게|사용자|관리자"
    r"|담당|안내|비밀번호|패스워드|암호|영문|숫자|대문자|소문자|대소문자|특수문자|필수|선택|없음|없습"
    r"|비공개|미정|동일|별도|생략|발급|입력|공유|요청|필요|저장|잊|발송|전송|링크|개수"
)
_NOTE: Final = re.compile(_NOTE_TERMS + r"|(?:이상|이하|이내|값)(?![가-힣])|[?？][\"'”’)\]]*\Z")
_NOTE_START: Final = re.compile(
    rf"[\"'“”‘’(\[]*(?:(?:{_NOTE_TERMS}|사내|회사|직원|고객|본인|해당|기존|초기|임시|현재|이전|최초|최소"
    r"|최대|매월|매년|분기|개인|로그인|계정|시스템|이메일|메일|생년월일|띄어쓰기|아래|뭐|왜|언제|어디|누가"
    r"|몇|모르)(?:[은는이가을를에의로도만과와나으]|에서|에게|부터|까지|마다|별로"
    r"|하|해|했|할|한|함|되|된|될|됩|됨|받|시|중|및|상|용|후|전|완료|불가|가능|[).,:·]|\Z)"
    r"|\S*(?:에서|에게|마다|부터|까지|적으로)\Z)"
)
_GIVES_VALUE: Final = re.compile(
    r"([가-힣]+?)\s?(?:으로|로)\s*(?:설정|변경|바꿔|바꿨|바꾸|지정|등록|입력|사용|해|하|했|할|부탁)"
    r"|[은는]\s+([가-힣]+?)(?:입니다|이에요|예요|이야|이다)?[.!~…]*\Z"
    r"|맞(?:나요|죠|지|아요|습니까)"
)
_MANNER: Final = re.compile(
    r"새|따|별도|임의|자동|수시|강제|이상|이하|이내|숫자|문자|영문|대문자|소문자|대소문자|특수문자|조합"
    r"|개수|자리|글자|아래|다음|무작위|랜덤|\S+적"
)

_PUBLIC_WORD = r"(?:[A-Z]{1,12}|[a-z]{1,12}|[A-Z][a-z]{1,11})"
_PUBLIC_CODE: Final = re.compile(
    rf"\d{{1,13}}|[A-Z0-9]{{1,9}}|[A-Z]{{2}}[A-Z0-9]{{9}}\d"
    rf"|{_PUBLIC_WORD}(?:[-_]{_PUBLIC_WORD}){{0,5}}"
)

_DEVICE_CODE: Final = re.compile(r"[B-DF-HJ-NP-TV-XZ]{4}-[B-DF-HJ-NP-TV-XZ]{4}")
_SIGN_IN: Final = re.compile(
    r"auth(?!ors?(?![a-z]))|callback|verif|confirm|(?<!p)reset|activat|log[-_]?in"
    r"|(?<![a-z])sign[-_]?in|[?&#]state="
)
_SAMPLE_LOGIN: Final = re.compile(r"(?i:user(?:name)?:pass(?:word|wd)?)")
_KEY_FILE: Final = re.compile(
    r"(?i:GOOGLE_APPLICATION_CREDENTIALS)[\"']?[ \t]*[:=][ \t]*[\"']?"
    r"(?:(?:~|\.{1,2}|\$\{?\w+\}?|[A-Za-z]:)?[\\/]|[\w.-]+\.json\b)"
)

_KEY_KINDS: Final = frozenset({"ant", "proj", "svcacct", "admin", "or", "lf", "live", "test"})
_TITLE_PART: Final = re.compile(r"[a-z]{1,20}|\d{1,8}|[a-z\d]{1,6}")
_TITLE_WORD: Final = re.compile(r"(?=[a-z]*[aeiouy])[a-z]{3,20}")
_ADDRESS_EDGE: Final = re.compile(r"[\s\"'`<>()\[\]]")
_FILE_TYPE: Final = re.compile(
    r"\.(?:pdf|docx?|xlsx?|pptx?|hwpx?|html?|md|txt|csv|json|png|jpe?g|gif|webp|svg|mp4|zip)"
    r"(?![A-Za-z0-9])"
)

_CHAIN: Final = re.compile(
    rf"{_NAME}(?:\.{_NAME}|\[(?:[^\[\]\"']|{_QUOTED})*\]"
    rf"|\((?:[^()\"']|{_QUOTED}|\((?:[^()\"']|{_QUOTED})*\))*\))*"
)
_NESTED: Final = re.compile(r"\((?:[^()]|\([^()]*\))*\)|\[[^\[\]]*\]")


def _around(match: re.Match[str]) -> tuple[str, str]:
    """What stands before and after a match in the address that holds it."""
    text, (start, end) = match.string, match.span()
    before = _ADDRESS_EDGE.split(text[max(0, start - _LONGEST_NOTE) : start])[-1]
    return before, _ADDRESS_EDGE.split(text[end : end + _LONGEST_NOTE], maxsplit=1)[0]


def _public_code(match: re.Match[str]) -> bool:
    """``?code=005930`` names a stock, but ``/verify?code=482913`` signs somebody in."""
    name, _, value = match[0].partition("=")
    value = re.split(r"[#\"'<]|[^\x21-\x7e]", value, maxsplit=1)[0].rstrip(".,;:)]}>!?")
    return (
        name[1:].lower() == "code"
        and _PUBLIC_CODE.fullmatch(value) is not None
        and _DEVICE_CODE.fullmatch(value) is None
        and _SIGN_IN.search("".join(_around(match)).lower()) is None
    )


def _titled(match: re.Match[str]) -> bool:
    """``/sk-hynix-posts-record-profit`` names an article and ``sk-telecom-plan.pdf`` a file.

    Anywhere else such words may be a key that somebody made up.
    """
    parts = re.split(r"[-_]", match[0])[1:]
    words = sum(_TITLE_WORD.fullmatch(part) is not None for part in parts)
    if (
        parts[0] in _KEY_KINDS
        or words < max(2, len(parts) / 2)
        or not all(_TITLE_PART.fullmatch(part) for part in parts)
        or _names_credential(match[0])
    ):
        return False
    _, scheme, path = _around(match)[0].rpartition("://")
    in_address = bool(scheme) and "?" not in path and "#" not in path
    return in_address or _FILE_TYPE.match(match.string, match.end()) is not None


def ordinary_signature(match: re.Match[str]) -> bool:
    """Whether text shaped like a credential is an article, a public code or a placeholder."""
    found = match[0]
    if found[0] in "?&#":
        value = re.split(r"[\"'`]|[^\x21-\x7e]", found.partition("=")[2], maxsplit=1)[0]
        return _public_code(match) or _PLACEHOLDER.fullmatch(value.rstrip(".,;:)]!")) is not None
    if found.endswith("@"):
        login = found[:-1].partition("://")[2]
        password = login.partition(":")[2]
        return any((_SAMPLE_LOGIN.fullmatch(login), _PLACEHOLDER.fullmatch(password)))
    return found.startswith("sk-") and _titled(match)


def _mixed(text: str) -> bool:
    return re.search(r"[A-Za-z]\d|\d[A-Za-z]", text) is not None


def _plain(text: str) -> bool:
    return not _mixed(text) and not re.search(r"[\"'“”‘’]", text)


def _names_credential(text: str) -> bool:
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", text)
    return any(_CREDENTIAL_WORD.fullmatch(word) for word in words)


def _type_end(text: str) -> int | None:
    match = _TYPE.match(text)
    if match is None or not _TYPE_WORD.search(match.group()):
        return None
    return match.end()


def _korean_note(text: str) -> bool:
    if not re.match(r"[\"'“”‘’(\[]*[가-힣\d]", text):
        return False
    words = _COUNT.sub("개수", text).split()
    if not words or not all(
        _KOREAN_WORD.fullmatch(word) or _TYPE_NOTE.fullmatch(word) for word in words
    ):
        return False
    if len(words) == 1:
        return _NOTE_WORD.fullmatch(words[0]) is not None
    note = " ".join(words)
    stated = [match[1] or match[2] or "" for match in _GIVES_VALUE.finditer(note)]
    return (
        _NOTE_START.match(words[0]) is not None
        and _NOTE.search(note) is not None
        and all(_MANNER.fullmatch(word) or _NOTE_WORD.fullmatch(word) for word in stated)
    )


def _rule(text: str) -> bool:
    return _plain(text) and _RULE.fullmatch(text) is not None


def describes(value: str) -> bool:
    """Whether a quoted or stored value describes a credential instead of being one."""
    value = value.strip()
    if not value or value in MASKED_VALUES or _PLACEHOLDER.fullmatch(value):
        return True
    if _korean_note(value) or _rule(value):
        return True
    if not _plain(value):
        return False
    end = _type_end(value)
    return _STATUS.fullmatch(value) is not None or (
        end is not None and re.fullmatch(r"\s*(?:\(.*\))?", value[end:]) is not None
    )


def _ends_at(text: str, index: int) -> bool:
    """Whether a name or type stops here: a password may start like one and go on."""
    glued = _TOKEN.match(text, index)
    return glued is None or _CLOSED.fullmatch(glued[0]) is not None


def _expression(text: str, start: int) -> str:
    """The unquoted value up to a separator, its line's end or the bracket enclosing it."""
    depth, quote, index, line_end = 0, "", start, None
    while index < len(text) and index - start < (_LONGEST_CALL if depth else _LONGEST_NOTE):
        char = text[index]
        if char in "\r\n":
            line_end = line_end or index
            if not depth:
                break
            quote = ""
        elif quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            before = text[start:index].rstrip("bfru")
            if before and before[-1] not in " \t\n([{,=:+":
                break
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if not depth:
                break
            depth -= 1
        elif char in ",;" and not depth:
            break
        index += 1
    return text[start : line_end if depth and line_end else index]


def _code_literal(before: str, value: str) -> bool:
    named = before.rstrip().endswith(("(", "[")) and (
        re.fullmatch(_ENV_NAME, value) is not None
        or re.fullmatch(r"[A-Za-z가-힣 _()'-]+[:?]\s*", value) is not None
        or (not re.search(r"\d", value) and _names_credential(value))
    )
    return named or describes(value) or (value.startswith("^") and value.endswith("$"))


def _hidden_literals(start: int, expression: str) -> list[Span]:
    return [
        (start + match.start(match.lastindex), start + match.end(match.lastindex))
        for match in _LITERAL.finditer(expression)
        if match.lastindex
        and not re.match(r"\s*:", expression[match.end() :])
        and not _code_literal(expression[: match.start()], match.group(match.lastindex))
    ]


def _refers(chain: str, key: str) -> bool:
    called = re.match(rf"({_NAME}(?:\.{_NAME})*)\(", chain)
    nested = "." in chain or "[" in chain
    if _CONFIG.match(chain):
        return nested or called is not None
    if called is not None:
        callee = called[1]
        known = "." in callee or _FUNCTION.fullmatch(callee) is not None
        return known or _names_credential(callee) or ")." in chain
    if nested:
        return _OBJECT.match(chain) is not None and _names_credential(chain)
    words = re.fullmatch(r"[A-Za-z$]+", chain) and not re.search(r"[a-z][A-Z]", chain)
    same = re.sub(r"[\W_]", "", chain).lower() == re.sub(r"[\W_]", "", key).lower()
    return bool(key) and _names_credential(chain) and (same or not words)


def _structure(expression: str) -> bool:
    skeleton = _LITERAL.sub("", expression)
    for part in re.split(r"[{}\[\],\n]", skeleton):
        _, colon, value = part.partition(":")
        value = value.strip()
        if colon and value and not (describes(value) or re.fullmatch(r"\d{1,3}", value)):
            return False
    return not _mixed(skeleton)


def _spans_at(text: str, start: int, key: str) -> list[Span] | None:
    """Secret literals inside an ordinary expression, or None when the value itself is one.

    ``key`` is the field being assigned where the text is code, so that a bare name reads as a
    variable: ``connect(password=password)``. In prose it is empty.
    """
    literal = _LITERAL.match(text, start)
    if literal and literal.lastindex:
        inner = literal.group(literal.lastindex)
        return [] if describes(inner) else [literal.span(literal.lastindex)]
    expression = _expression(text, start)
    if not _ends_at(text, start + len(expression)):
        return None
    line = expression.split("\n", 1)[0]
    note = text[start : start + _LONGEST_NOTE].split("\n", 1)[0].strip()
    end = _type_end(expression)
    if end is not None:
        default = _DEFAULT.match(expression, end)
        if default:
            return _spans_at(text, start + default.end(), key)
        rest = line[end:]
        return [] if _AFTER_TYPE.match(rest) and _plain(rest) else None
    if _korean_note(note) or _rule(note) or _STATUS.fullmatch(line.strip()):
        return []
    placeholder = _PLACEHOLDER.match(line) or _BOUND.match(line)
    if placeholder and _ends_at(line, placeholder.end()):
        return [] if line.startswith("$") or _plain(line[placeholder.end() :]) else None
    braces = _BRACES.match(expression)
    if braces and _ends_at(expression, braces.end()):
        if ":" not in _LITERAL.sub("", braces[0]):
            return _spans_at(text, start + 1, key)
        return _hidden_literals(start, braces[0]) if _structure(braces[0]) else None
    operand = _OPERAND.match(expression)
    if operand:
        return _spans_at(text, start + operand.end(), key)
    chain = _CHAIN.match(expression)
    if chain is None or not _ends_at(expression, chain.end()):
        return None
    skeleton = _LITERAL.sub("", expression)
    outside = _NESTED.sub("", _COMMENT.sub("", skeleton))
    if _mixed(skeleton) or re.search(r"\d", outside) or not _refers(chain.group(), key):
        return None
    return _hidden_literals(start, expression)


def assigned_spans(text: str, match: re.Match[str]) -> list[Span]:
    """Where the value of ``password: …`` or ``api_key = …`` holds a secret."""
    index = match.lastindex or 0
    start, end = match.span(index)
    if match.group(index) in MASKED_VALUES or not match.group(index).strip("*• "):
        return []
    if _KEY_FILE.match(text, match.start()):
        return []
    if index < 3:
        return [] if describes(match.group(index)) else [(start, end)]
    operator = _OPERATOR.match(text, start)
    at = operator.end() if operator else start
    line_start = text.rfind("\n", max(0, match.start() - _LONGEST_NOTE), match.start()) + 1
    before = text[max(line_start, match.start() - _LONGEST_NOTE) : match.start()]
    code = (
        operator
        or before.endswith(".")
        or text.startswith("{", at)
        or _CALL_ARGUMENT.search(before)
    )
    found = _spans_at(text, at, text[match.start() : start] if code else "")
    if found is not None:
        return found
    token = _TOKEN.match(text, at)
    return [token.span()] if token else [(start, end)]

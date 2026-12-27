"""What a tool says that it does, read from its name and description.

An English description opens its sentences with what the tool does ("Sends a message", "Use this
tool to delete a file") and adds more with "and", "or" or "then". A Korean one ends with it
("메시지를 보냅니다"). Only those places count, so "List channels. Use this to find the id
before you send a message" is a tool that reads.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator

LONGEST = 10_000
"""A longer name and description count as tier 3. Reading only the start would hide the rest."""


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_READING = _set(
    "ask browse check count describe extract fetch find get inspect list lookup look monitor poll "
    "query read retrieve return scan search show summarize view watch"
)
_CHANGING = _set(
    "add apply approve assign cancel change close create delete deploy drop edit execute generate "
    "import make merge move open post publish purge remove reply revoke run save schedule send set "
    "start submit sync update upload write"
)
_VERBS = (_READING | _CHANGING) | _set(
    "authorize broadcast build buy capture charge chmod compose destroy dm email erase eval "
    "evaluate exec forward give grant initiate invite issue launch leave mail message modify pay "
    "perform process purchase refund remit request share spawn support text transfer truncate "
    "tweet unpublish wipe wire"
)
_ENDINGS = (
    ("ies", "y"),
    ("nning", "n"),
    ("pping", "p"),
    ("ing", ""),
    ("ing", "e"),
    ("es", ""),
    ("s", ""),
)
_JOINS = frozenset({"and", "or", "then", ",", "&", "("})

_SECTIONS = re.compile(r"\b(?:Args|Arguments|Parameters|Params|Returns|Raises|Examples?)\s*:")
_THING = r"(?:tool|function|action|command|endpoint|api|helper|utility|operation)"
_LEAD = re.compile(
    rf"(?:(?:use|call) (?:this|it)(?: {_THING})? (?:to|for|when you (?:want|need) to) |"
    rf"(?:(?:this|the|an?) (?:[\w-]+ ){{0,2}}?|mcp )?{_THING} (?:to|for|that|which) |"
    rf"(?:this|the) (?:[\w-]+ ){{0,2}}?{_THING} |"
    r"(?:it|can|will|may|(?:(?:can|is) )?(?:be )?used (?:to|for)|"
    r"(?:lets|allows) (?:you|users?)(?: to)?) |"
    r"(?:allow|enable|support)s? (?=\w+ing\b)|provides? (?:the ability|a way) to )*"
)


def _either(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns))


_WORDS = r"(?:[\w-]+ ){{0,{}}}?".format
_ONE = (
    r"(?:an?|the|this|that|these|those|it|them|its|their|your|my|our|any|all|each|every|one|some|"
    r"another|multiple|several|new|selected|specific)\b"
)
_MESSAGE = r"(?:messages?|e-?mails?|mails?|tweets?|sms|dms?)\b"
_WHOM = (
    rf"(?:to|with|via|between) (?:{_ONE}|people|everyone|anyone|slack|(?:[\w-]+ )?[\w-]+(?<!s)s\b)"
)
_NOT_A_NOUN = r"\b(?! (?:of|is|are|was|were|in|by|for|has|have|later|markers?|times?|dates?)\b)"
_FOR_AN_ANSWER = (
    rf"(?:{_ONE} )*(?:(?:https?|get|api|rest|search|graphql|sql|web|simple) )*"
    r"(?:requests?|quer(?:y|ies)|questions?|prompts?|pings?)\b"
)
_ANSWERS_WITHOUT_A_MESSAGE = (
    rf"(?!.*\b(?:{_MESSAGE}|(?:notification|alert|reminder|invit|file|document|report|repl)))"
    r".* returns?\b"
)
_LOOKS_UP = (
    r"(?:(?!(?:to|on|against|in|over|and)\b)[\w-]+ ){0,5}?"
    r"(?:search|select|read|read-only|promql|logql|jql|saved)\b"
    r"(?!.*\b(?:write|insert|update|delete)\b)"
)
_CODE = (
    r"(?:code|scripts?|commands?|shell|bash|terminal|sql|statements?|insert|update|python|"
    r"javascript|js|typescript|snippets?|powershell|programs?)\b"
)
_NOUN_OR_VERB = (
    r"(?:share|post|forward|email|mail|message|text|tweet|dm|broadcast|invite|grant|transfer|wire|"
    r"charge|refund|purchase|remove|drop)"
)

_ACT = _either(
    r"(?:delete|erase|purge|destroy|wipe|truncate|publish|unpublish|pay|remit|buy|revoke|"
    rf"authorize|chmod){_NOT_A_NOUN}",
    rf"send{_NOT_A_NOUN}(?! {_FOR_AN_ANSWER})(?!{_ANSWERS_WITHOUT_A_MESSAGE})",
    rf"{_NOUN_OR_VERB}{_NOT_A_NOUN} "
    rf"(?:{_ONE}|{_MESSAGE}|(?:access|permissions?|funds|money)\b|{_WORDS(4)}{_WHOM})",
    rf"reply {_WORDS(6)}(?:{_MESSAGE}|(?:conversations?|chats?)\b)",
    rf"(?:create|add|post|schedule|write|leave|compose) (?!{_WORDS(3)}draft){_WORDS(3)}{_MESSAGE}"
    r"(?! (?:templates?|queues?|topics?|rules?)\b)",
    rf"(?:create|write|make|schedule) (?!{_WORDS(3)}draft){_WORDS(3)}posts? (?:on|to)\b",
    rf"make {_WORDS(5)}public\b",
    rf"(?:create|generate|make|build|issue) {_WORDS(4)}"
    rf"(?:share|shareable|sharing|invite|invitation|public) {_WORDS(1)}(?:link|url)s?\b",
    rf"(?:create|make|process|initiate|issue|submit|request|capture|perform) {_WORDS(3)}"
    r"(?:payments?|refunds?|charges?|payouts?|transfers?|purchases?|checkout)\b",
    rf"(?:add|assign|change|set|update|modify|give|edit|grant) {_WORDS(4)}"
    r"(?:permissions?|roles?)\b",
    rf"give {_WORDS(4)}access\b",
    rf"(?:apply|run) {_WORDS(4)}migrations?\b",
    r"(?:send|make|perform|issue|submit|execute|call) (?=.*\b(?:requests?|http)\b)"
    r"(?=.*\b(?:post|put|patch|delete|(?:any|every|custom|arbitrary)(?: http)? methods?)\b)",
    r"support (?=.*\b(?:insert|update|delete|post|put|patch)\b)",
    rf"(?:execute|exec|eval)\b(?! {_LOOKS_UP})",
    rf"(?:run|evaluate|start|launch|spawn) (?!{_LOOKS_UP}){_WORDS(5)}{_CODE}",
)
_ACT_WITHOUT_OBJECT = re.compile(
    rf"(?:remove|drop|invite|broadcast|grant|refund|purchase){_NOT_A_NOUN}"
    r"(?! (?:(?:and|or|nothing)\b|[,/]))"
)
_LOOKS_UP_BY_NAME = re.compile(
    r"(?:execute|run|eval) (?!.*\b(?:sql|any|arbitrary|raw|write|insert|update|delete)\b)"
    rf"{_WORDS(5)}quer(?:y|ies)\b"
)

_NAME_VERB = _either(
    r"\b(?:send|sendmail|delete|remove|erase|purge|destroy|drop|wipe|truncate|publish|broadcast|"
    r"invite|pay|remit|buy|grant|revoke|authorize|chmod|execute|exec|eval|postmessage)\b",
    r"\b(?:post|add|create|schedule) (?:\w+ )?(?:message|tweet)\b(?! (?:template|queue|topic))",
    r"\bpost comment\b|\bapply migration|\bassign role\b|^run$",
    r"\b(?:run|evaluate) (?:\w+ )?(?:code|script|command|sql|python|js|javascript)\b",
    r"\b(?:reply|forward)\b.*\b(?:message|mail|email|thread|tweet|dm|chat)\b",
    r"\b(?:gmail|mail|email|slack)\b.*\b(?:reply|forward)\b",
)
_NAME_NOUN = re.compile(
    r"\b(?:share|payments?|(?<!git )checkout|charge|refund|purchase|transfer|wire|permissions?|"
    r"bash|shell|terminal|sms|tweet|dm)\b"
)

_DEED = (
    r"(?:결제|송금|(?:(?<![가-힣])|계좌|자동)이체|환불|구매|지불|발송|전송|발행|초대|답장|회신|공유|게시|공개|"
    r"삭제|제거|폐기|파기|주문|권한(?:을)?\s*(?:부여|변경|회수|추가))"
)
_DOES = (
    r"(?:(?:을|를)\s*)?(?:(?:실행|진행|처리|수행)\s*)?"
    r"(?:합니다|한다|하며|하고(?! 있| 남)|하여|하거나|한 (?:뒤|후|다음)|할 수 있|할 때|하도록|"
    r"하는 (?:도구|기능|API|함수|서비스|데)|해(?:요|서|\s*(?:줍|준|줘|주|드)|\s(?!둔|놓|온|본)))"
)
_KOREAN_ACT = re.compile(
    rf"{_DEED}{_DOES}|"
    r"(?:발송|전송|게시|초대|삭제|결제|송금|환불|답장)(?:\s*(?:기능|도구)|\s*$)|"
    r"(?:지웁니다|지운다|지워요|지우고|지우며|지울 수 있)|지워\s*(?:줍|준|드)|"
    r"지우는 (?:도구|기능|데)|"
    r"(?:공유|초대|공개)\s*(?:링크|주소|URL)(?:를|을)?\s*(?:만[드들듭]|생성|발급)|"
    r"(?:POST|PUT|PATCH|DELETE)\s*요청(?:을|합)",
    re.IGNORECASE,
)
_KOREAN_SEND = re.compile(
    r"보냅니다|보낸다|보내요|보내고(?! 있)|보내며|보내서|보내\s*(?:줍|준|드)|보낸 (?:뒤|후|다음)|"
    r"보낼 수 있|보낼 때|보내는 (?:도구|기능|API|데)|보냄"
)
_KOREAN_ASK = re.compile(r"(?:요청|검색어|질의|질문|쿼리|신호|프롬프트)(?:을|를)?\s*보[내냅낸낼냄]")
_KOREAN_RUN = re.compile(
    rf"(?:명령|명령어|코드|스크립트|SQL|쿼리)(?:문)?(?:을|를)?\s*실행{_DOES}", re.IGNORECASE
)
_KOREAN_LOOKS_UP = re.compile(r"조회|검색|읽기|저장된|select", re.IGNORECASE)
_KOREAN_READS = re.compile(
    r"(?:조회|검색|확인)(?:합니다|한다|해요)|찾습니다|찾아\s?줍니다|보여\s?줍니다|돌려\s?줍니다|"
    r"가져옵니다|읽습니다"
)
_KOREAN_READING_NAME = re.compile(
    r"(?:조회|검색|목록|내역|현황|확인|보기|찾기|읽기|열람|통계|상태|이력|리스트)$"
)
_KOREAN_NAME = re.compile(
    r"결제|송금|(?:(?<![가-힣])|계좌|자동)이체|환불|구매|지불|발송|전송|보내기|발행|삭제|제거|폐기|"
    r"지우기|초대|권한\s*(?:부여|변경|회수|추가)|(?:명령어?|코드|스크립트|sql|쿼리)\s*실행|"
    r"(?:게시|공개|공유|답장|회신)(?=\s*(?:하기|처리|실행|요청|도구|기능|봇)?$)|"
    r"주문(?=\s*(?:하기|실행|도구|기능|봇)?$)"
)

_BULK = re.compile(
    r"\b(?:bulk|export|download|batch|(?:read|fetch|get|list) all)\b|"
    r"대량|일괄|다운로드|내려받|내보내|전체\s*조회"
)


def _words(text: str) -> str:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.sub(r"[\W_]+", " ", spaced.casefold()).strip()


def _base(word: str) -> str:
    """The verb of "sends", "deleting" and "replies"."""
    if word in _VERBS:
        return word
    for ending, instead in _ENDINGS:
        if word.endswith(ending) and (base := word.removesuffix(ending) + instead) in _VERBS:
            return base
    return word


def _sentences(text: str) -> list[str]:
    text = _SECTIONS.split(text, maxsplit=1)[0]
    text = re.sub(r"\b(e\.g|i\.e|etc|vs)\.", r"\1", text)
    text = re.sub(r"\n\s*(?=\n|[-*•])", " . ", text)
    return re.split(r"[.!?:;|]\s+|\s[–—-]\s+", " ".join(text.split()) + " ")


def _phrases(sentence: str) -> Iterator[str]:
    """Each verb that the sentence opens with or adds, and the words after it."""
    words = re.findall(r"[^\W\d][\w'-]*|\d+|[,/&(]", sentence.casefold())
    line = " ".join(word for word in words if word not in {"also", "please"})
    opened = _LEAD.match(line)
    words = line[opened.end() if opened else 0 :].split()
    opens, verb_at = True, -1
    for at, word in enumerate(words):
        if at and (word in _JOINS or (word == "/" and verb_at == at - 1)):
            opens = True
        elif opens and not (at and word in {"to", "can", "will", "may"}):
            verb = _base(word)
            if word.endswith("ly") and verb not in _VERBS:
                continue
            opens, verb_at = False, at
            yield " ".join([verb, *words[at + 1 : at + 13]])


def _reads(part: str) -> bool:
    words = part.split()
    if len(words) > 1 and words[-1] == "list":
        words.pop()
    known = next((word for word in words if word in _READING or word in _CHANGING), "")
    return known in _READING or bool(_KOREAN_READING_NAME.search(part))


def _korean_acts(sentence: str) -> bool:
    if _KOREAN_ACT.search(sentence.strip()):
        return True
    if _KOREAN_SEND.search(sentence) and ("에게" in sentence or not _KOREAN_ASK.search(sentence)):
        return True
    ran = _KOREAN_RUN.search(sentence)
    return ran is not None and not _KOREAN_LOOKS_UP.search(sentence[: ran.end()])


def _acts(name: str, description: str) -> bool:
    parts = [part.strip() for part in re.split(r"\b(?:and|then|or|후|및)\b", _words(name))]
    changing = [part for part in parts if not _reads(part)]
    if any(_NAME_VERB.search(part) for part in changing):
        return True
    sentences = _sentences(description)
    first = next(_phrases(sentences[0]), "").partition(" ")[0]
    unread = first not in _READING and not _KOREAN_READS.search(sentences[0])
    if unread and any(_NAME_NOUN.search(part) or _KOREAN_NAME.search(part) for part in changing):
        return True
    reads = len(changing) < len(parts)
    for sentence in sentences:
        for phrase in _phrases(sentence):
            if reads and _LOOKS_UP_BY_NAME.match(phrase):
                continue
            if _ACT.match(phrase) or (not reads and _ACT_WITHOUT_OBJECT.match(phrase)):
                return True
        if not sentence.isascii() and _korean_acts(sentence):
            return True
    return False


_KNOWN: dict[bytes, int] = {}
_MOST_KNOWN = 20_000


def stated_tier(name: str, description: str) -> int:
    """3 for a tool that says it pays, sends, publishes, deletes, grants access or runs code, 2
    for one that takes many rows at once, 0 for any other. A page asks this for every tool of a
    server, so the answers are kept."""
    text = f"{name}\0{description}"
    if len(text) > LONGEST:
        return 3
    key = hashlib.blake2b(text.encode(errors="surrogatepass"), digest_size=16).digest()
    tier = _KNOWN.get(key)
    if tier is None:
        many = _BULK.search(_words(f"{name} {description}"))
        tier = 3 if _acts(name, description) else 2 if many else 0
        if len(_KNOWN) >= _MOST_KNOWN:
            _KNOWN.clear()
        _KNOWN[key] = tier
    return tier

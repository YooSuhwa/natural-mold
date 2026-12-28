"""What a tool says that it does, read from its name and description.

An English description opens its sentences with what the tool does ("Sends a message", "Use this
tool to delete a file") and adds more with "and", "or" or "then". A Korean one ends with it
("메시지를 보냅니다"). Only those places count, so "List channels. Use this to find the id
before you send a message" is a tool that reads. Until a sentence has said what the tool does, it
can also say so in other words: "You can", "An app for", "삭제됩니다" or only "카드 결제 API".
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator

LONGEST = 10_000
"""A longer name and description count as tier 3. Reading only the start would hide the rest."""
_LONGEST_PHRASE = 1_000
"""A dozen words are never this long, and some rules read the rest of a phrase at each word."""


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_READING = _set(
    "ask browse calculate check compare compute count describe detect display estimate explain "
    "extract fetch find get identify inspect list lookup look monitor poll preview query read "
    "retrieve return scan search show suggest summarize validate verify view watch"
)
_CHANGING = _set(
    "add apply approve assign cancel change close create delete deploy drop edit execute generate "
    "import make merge move open post publish purge remove reply revoke run save schedule send set "
    "start submit sync update upload write"
)
_VERBS = (_READING | _CHANGING) | _set(
    "attach authorize bring broadcast build buy call capture charge chmod clear compose deposit "
    "destroy discard dm donate email empty enable erase eval evaluate exec fax flush forward give "
    "grant initiate invite invoke issue launch leave mail message modify notify page pay perform "
    "place process promote prune purchase push put queue refund remit repost request resend reset "
    "sell share spawn support swap switch terminate text throw trade transfer trash trigger "
    "truncate turn tweet uninstall unpublish wipe wire withdraw"
)
_ENDINGS = (
    ("ies", "y"),
    ("nning", "n"),
    ("rring", "r"),
    ("pping", "p"),
    ("tting", "t"),
    ("ing", ""),
    ("ing", "e"),
    ("es", ""),
    ("s", ""),
)
_JOINS = frozenset({"and", "or", "then", ",", "&", "("})
_MODALS = _set("after before can cannot could may might should to when while will without you")
_HOW = _set("batch bulk force hard http mass soft")


def _either(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns))


_WORDS = r"(?:[\w'-]+ ){{0,{}}}?".format
_ONE = (
    r"(?:an?|the|this|that|these|those|it|them|its|their|your|my|our|any|all|each|every|one|some|"
    r"another|multiple|several|new|selected|specific)\b"
)

_SECTIONS = re.compile(r"\b(?:Args|Arguments|Parameters|Params|Returns|Raises|Examples?)\s*:")
_TAG = re.compile(r"\s*(?:\[[^\]]{1,40}\]|\([^)]{1,40}\))")
_KIND = (
    r"(?:(?!(?:of|in|on|by|from|to|for|with|about|that|which|and|or|not|no|never|an?|the|this|"
    r"these|those|your|its|other|another|avoid|using|use|see|unlike|when|if|before|after|without) )"
    r"[\w'-]+ ){{0,{}}}?"
).format
_THING = (
    r"(?:tools?|functions?|actions?|commands?|endpoints?|apis?|helpers?|utility|utilities|"
    r"operations?|methods?)"
)
_PROGRAM = (
    r"(?:servers?|services?|clients?|interfaces?|integrations?|connectors?|library|plugins?|bots?|"
    r"modules?|apps?|wrappers?|extensions?)"
)
_WHO = (
    r"(?:(?:an?|the|your|any|ai|llm) ){0,3}(?:you|users?|people|teams?|anyone|claude|chatgpt|"
    r"models?|llms?|agents?|assistants?|bots?)"
)
_WHEN = rf"when(?:ever)? {_WHO} (?:wants?|needs?) to"
_LEAD = re.compile(
    rf"(?:(?:use|call) (?:this|it)(?: {_THING})? (?:to|for|{_WHEN}) |"
    rf"(?:(?:this|the|an?) {_KIND(2)}|mcp )?{_THING} (?:to|for|that|which) |"
    rf"(?:this|the|these) {_KIND(2)}{_THING} |"
    rf"(?:with|using) (?:this|the) {_KIND(2)}{_THING} (?:, )?(?:{_WHO} can )?|"
    r"you can (?=(?:use|call) (?:this|it)\b)|"
    r"(?:it|this)(?:'s| is) |this (?=(?:can|will|may|[a-z]+s) )|"
    r"(?:it|can|will|may|(?:(?:can|is|should|must|to) )?(?:be )?used (?:to|for)) |"
    r"(?:responsible for|(?:the )?ability to|(?:attempts?|tries) to|use to) |"
    r"automates? (?=\w+ing\b)|"
    rf"(?:let|allow|enable|help)s? {_WHO}(?: to)? |helps? (?:to )?|"
    r"(?:allow|enable|support|handle)s? (?=\w+ing\b)|"
    rf"(?:allow|enable)s? (?:[\w'-]+ ){{1,4}}?to (?!{_ONE})|"
    rf"(?:provide|give)s? (?:{_WHO} )?(?:the ability|a way|permission) to |"
    rf"provides? (?=(?:an? )?{_KIND(2)}{_THING} (?:to|for|that|which) )|"
    rf"makes? it (?:easy|easier|simple|possible) (?:for {_WHO} )?to )*"
)
_OPENING = re.compile(
    rf"(?:for (?=\w+ing\b)|{_WHO} (?:can|may) |(?:this|the) {_KIND(2)}{_PROGRAM} |"
    rf"useful (?:(?:for )?{_WHEN}|for|to) |to (?=[\w-]+ {_ONE})|"
    rf"(?!(?:{'|'.join(sorted(_READING | _CHANGING))})(?:e?s)? )(?:(?:an?|the|this|our) )?"
    rf"{_KIND(3)}(?:{_THING}|{_PROGRAM}) "
    r"(?:to|for|that|which|around|over) )"
)
_FOR_DOING = re.compile(r"for (?=\w+ing\b)")
_BY = re.compile(rf"\bby (?=\w+ing {_ONE})")
_TOLD = re.compile(rf"\w+s\b|[\w-]+ {_ONE}")

_MESSAGE = r"(?:messages?|e-?mails?|mails?|tweets?|sms|dms?|announcements?)\b"
_WHOM = (
    rf"(?:to|with|via|between) (?:{_ONE}|people|everyone|anyone|slack|(?:[\w-]+ )?[\w-]+(?<!s)s\b)"
)
_NOT_A_NOUN = (
    r"\b(?! (?:(?:that )?(?:is|are|was|were|has|have)|of|in|by|for|later|markers?|times?|dates?)\b)"
)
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
    r"javascript|js|typescript|snippets?|powershell|applescript|macros?|programs?|cells?|"
    r"notebooks?)\b"
)
_NOUN_OR_VERB = (
    r"(?:share|post|repost|forward|email|mail|fax|message|text|tweet|dm|broadcast|invite|grant|"
    r"transfer|wire|charge|refund|purchase|remove|drop|trash)"
)
_PLACE = (
    r"(?:workspace|repository|repo|organization|organisation|org|team|group|channel|project|"
    r"folder|drive|server|account|space|site)s?\b"
)
_PUBLISHED = (
    r"(?:repository|repositories|repo|project|post|video|page|document|file|folder|bucket)s?"
)

_ACT = _either(
    r"(?:delete|erase|purge|prune|discard|destroy|wipe|truncate|uninstall|publish|unpublish|pay|"
    rf"donate|remit|buy|revoke|authorize|chmod){_NOT_A_NOUN}|pay for\b",
    rf"get rid of\b|throw {_WORDS(1)}away\b",
    r"(?:grant|revoke) .*\b(?:access|privileges|permissions)\b",
    rf"(?:re)?send{_NOT_A_NOUN}(?! {_FOR_AN_ANSWER})(?!{_ANSWERS_WITHOUT_A_MESSAGE})",
    rf"{_NOUN_OR_VERB}{_NOT_A_NOUN} "
    rf"(?:{_ONE}|{_MESSAGE}|(?:access|permissions?|funds|money)\b|{_WORDS(4)}{_WHOM})",
    rf"reply {_WORDS(6)}(?:{_MESSAGE}|(?:conversations?|chats?)\b)",
    rf"(?:create|add|post|schedule|write|leave|compose) (?!{_WORDS(3)}draft){_WORDS(3)}{_MESSAGE}"
    r"(?! (?:templates?|queues?|topics?|rules?)\b)",
    rf"(?:create|write|make|schedule) (?!{_WORDS(3)}draft){_WORDS(3)}posts? (?:on|to)\b|"
    rf"queue {_WORDS(3)}(?:posts?|{_MESSAGE})",
    rf"notify{_NOT_A_NOUN}(?! (?:you|me)\b)",
    rf"(?:push|trigger|raise) {_WORDS(4)}(?:notifications?|alerts?|alarms?|{_MESSAGE})"
    r"(?! (?:rules?|settings?|channels?)\b)",
    rf"page {_WORDS(3)}(?:on-call|on call|oncall|engineers?|responders?)\b",
    rf"(?:launch|start|run) {_WORDS(4)}campaigns?\b",
    rf"(?:place|make|initiate|start) {_WORDS(2)}(?:phone|voice|outbound) calls?\b",
    rf"(?:upload|share) {_WORDS(5)}to (?:{_ONE} )?"
    r"(?:youtube|instagram|facebook|tiktok|twitter|linkedin|threads|reddit)\b",
    rf"make {_WORDS(5)}public\b",
    rf"(?:set|change|switch|turn) {_WORDS(5)}(?:to|as) public\b(?! (?:keys?|ips?|address))",
    rf"enable {_WORDS(2)}(?:public|anonymous) access\b",
    r"(?:create|generate|make|share|open|upload) .*\b(?:anyone|everyone)\b.* can "
    r"(?:view|see|read|open|access|edit|download)\b",
    rf"(?:set|change|switch|update) {_WORDS(3)}"
    rf"(?:{_PUBLISHED} visibility|visibility of {_WORDS(2)}{_PUBLISHED})\b",
    rf"(?:create|generate|make|build|issue) {_WORDS(4)}"
    rf"(?:share|shareable|sharing|invite|invitation|public) {_WORDS(1)}(?:link|url)s?\b",
    rf"(?:create|make|process|initiate|issue|submit|request|capture|perform|approve) {_WORDS(3)}"
    r"(?:payments?|refunds?|charges?|payouts?|transfers?|purchases?|donations?|checkout)\b",
    rf"(?:place|submit) {_WORDS(3)}orders?\b",
    rf"(?:withdraw|deposit|sell|trade|swap) {_WORDS(3)}"
    r"(?:funds|money|cash|salaries|shares?|stocks?|tokens?|coins?|crypto|cryptocurrency)\b",
    rf"(?:move|give) {_WORDS(3)}(?:funds|money|cash|tokens|coins|crypto)\b",
    rf"(?:add|assign|change|set|update|modify|give|edit|grant) {_WORDS(4)}"
    r"(?:permissions?|roles?|access control|acls?)\b",
    rf"(?:give {_WORDS(4)}access|approve {_WORDS(4)}access requests?)\b",
    rf"(?:add|attach|put|create|update) {_WORDS(3)}(?:iam|inline|access|bucket|managed) "
    r"polic(?:y|ies)\b",
    rf"add {_WORDS(3)}collaborators?\b",
    r"add .* as (?:an? )?(?:collaborator|member|admin|owner|guest)\b",
    rf"(?:add|bring) {_WORDS(3)}(?:users?|members?|guests?|people|someone) (?:in)?to "
    rf"{_WORDS(4)}{_PLACE}",
    rf"(?:make|promote) {_WORDS(5)}(?:admin|administrator|owner|moderator)s?\b",
    r"(?:change|set|update|edit) who can\b",
    rf"(?:create|generate|issue|add) {_WORDS(4)}(?:api|access|ssh|deploy) keys?\b",
    rf"move {_WORDS(6)}(?:trash|recycle bin)\b",
    rf"(?:clear|empty|flush|reset) {_WORDS(6)}"
    r"(?:trash|recycle bin|rows?|records?|databases?|tables?|worksheets?|migrations?|history)\b"
    r"(?! (?:filters?|formats?|formatting|selection)\b)",
    rf"terminate {_WORDS(6)}(?:instances?|servers?|clusters?|accounts?)\b",
    rf"(?:apply|run) {_WORDS(4)}migrations?\b",
    r"(?:send|make|perform|issue|submit|execute|call) (?=.*\b(?:requests?|http)\b)"
    r"(?=.*\b(?:post|put|patch|delete|(?:any|every|custom|arbitrary)(?: http)? methods?)\b)",
    r"call delete\b",
    r"support (?=.*\b(?:insert|update|delete|post|put|patch)\b)",
    rf"(?:execute|exec|eval)\b(?! {_LOOKS_UP})",
    rf"(?:run|evaluate|start|launch|spawn|invoke) (?!{_LOOKS_UP}){_WORDS(5)}{_CODE}",
)
_ACT_WITHOUT_OBJECT = re.compile(
    rf"(?:remove|drop|invite|broadcast|grant|refund|purchase){_NOT_A_NOUN}"
    r"(?! (?:(?:and|or|nothing)\b|[,/]))"
)
_ACT_AS_A_NOUN = re.compile(
    r"\b(?:payments?|refunds?|payouts?|(?:money|funds?|bank|wire) transfers?) "
    r"(?:processing|through|via|with|between|from|to)\b|"
    r"\b(?:deletion|removal|erasure|revocation|publication|execution|wipe) (?:of|for)\b|"
    rf"\b(?:delivery|distribution) of {_WORDS(4)}{_MESSAGE}|"
    r"\b(?:e-?mail|sms|message|push notification) (?:sender|delivery)\b"
    r"(?! (?:status|reports?|receipts?|history|logs?|rates?|times?|settings?|stat(?:istic)?s|ids?|"
    r"names?|address(?:es)?|events?|insights?|analytics)\b)|"
    r"\b(?:python|javascript|js|node|sql|bash|shell|code|commands?|scripts?) "
    r"(?:interpreter|repl|runner|executor|execution|sandbox|console|terminal)\b|"
    r"\b(?<!that )(?<!which )(?<!who )(?:is|are|gets?|will be) (?:immediately |permanently |then )?"
    r"(?:sent|e?mailed|published|posted|deleted|erased|executed|charged|refunded|paid|transferred|"
    r"invited|granted|revoked)\b"
)
_NO_WAY_BACK = re.compile(
    r"\b(?:cannot|can't|can not) be (?:undone|reversed|recovered|restored)\b|\birreversibl|"
    r"\bno (?:undo|way back)\b|\b(?:is|are) (?:permanently |all )?lost\b|"
    r"(?:되돌릴|돌이킬|복구할|복원할) 수 없|복구되지 않|"
    r"(?:모두|전부|영구히|영구적으로) (?:사라|없어)"
)
_RUN_IT = re.compile(r"(?:run|evaluate) (?:it|them)\b")
_CODE_ANYWHERE = re.compile(rf"\b{_CODE}")
_LOOKS_UP_BY_NAME = re.compile(
    r"(?:execute|run|eval) (?!.*\b(?:sql|any|arbitrary|raw|write|insert|update|delete)\b)"
    rf"{_WORDS(5)}quer(?:y|ies)\b"
)

_NAME_VERB = _either(
    r"\b(?:send|sendmail|delete|remove|erase|purge|destroy|drop|wipe|truncate|publish|broadcast|"
    r"invite|pay|remit|buy|withdraw|grant|revoke|authorize|chmod|execute|exec|eval|postmessage)\b",
    r"^(?:notify|sell|uninstall|repost|fax)\b|\b(?:move to|empty) trash\b",
    r"\b(?:post|add|create|schedule) (?:\w+ )?(?:message|tweet)\b(?! (?:template|queue|topic))",
    r"\bpost comment\b|\bapply migration|\bassign role\b|\bpush notification\b|^run$",
    r"\b(?:place|submit) (?:\w+ )?order\b|\b(?:add|invite) (?:\w+ )?collaborators?\b",
    r"\bmake (?:\w+ )?(?:admin|public|call)\b|\bflush (?:\w+ )?(?:db|database|keys|all)\b",
    r"\bterminate (?:\w+ )?(?:instance|server|cluster|account)s?\b",
    r"\b(?:run|evaluate) (?:\w+ )?(?:code|script|command|sql|python|js|javascript)\b",
    r"\b(?:reply|forward)\b.*\b(?:message|mail|email|thread|tweet|dm|chat)\b",
    r"\b(?:gmail|mail|email|slack)\b.*\b(?:reply|forward)\b",
)
_NAME_NOUN = re.compile(
    r"^(?!.* (?:polic(?:y|ies)|history|status|info|details?|summary|report|notes?|templates?|"
    r"types?|methods?|limits?|rates?|logs?)$).*"
    r"\b(?:share|payments?|(?<!git )checkout|charge|refund|purchase|transfer|wire|permissions?|"
    r"bash|shell|terminal|sms|tweet|dm|trash)\b"
)

_KOREAN_TOOL = (
    r"(?:도구|기능|API|함수|서비스|데|(?:[\w-]+ ){0,2}?(?:도구|기능|API|함수|서비스|서버|봇|앱|"
    r"플러그인|커넥터)(?=입니다|이다|이며|이에요|예요|\s*$))"
)


def _said(stem: str, linked: str) -> str:
    """The endings that say that the tool does it: 보냅니다, 보내고, 보낼 수 있습니다, 보내기."""
    last = ord(stem[-1])
    polite, past, future, noun = (stem[:-1] + chr(last + final) for final in (17, 4, 8, 16))
    return (
        rf"(?:{polite}니다|{past}다|{stem}(?:며|거나|도록|고(?! 있| 남))|{past} (?:뒤|후|다음)|"
        rf"{future} (?:때|수 있(?:습|다|어|고|으|게|도|는 {_KOREAN_TOOL}))|{stem}는 {_KOREAN_TOOL}|"
        rf"(?:{noun}|{stem}기)(?=\s*(?:$|[,(]))|"
        rf"{linked}(?:요|서|\s?(?:줍|준다|줘|주[고며어는]|드)|\s(?!둔|놓|온|본|준|주|줘|줍|드)))"
    )


_DO = rf"(?:하여|{_said('하', '해')})"
_PUT = _said("올리", "올려")
_TURN = _said("바꾸", "바꿔")
_GIVE = _said("보내", "보내")
_HAND = _said("넘기", "넘겨")
_BY_MESSAGE = (
    r"(?:메일|문자|전화|메신저|카카오톡|카톡|알림톡|슬랙|팩스)(?:(?:와|과|나|이나) [가-힣]{1,6}?)?"
    r"(?:로|으로) (?:[^.]{0,20} )?"
)
_PEOPLE = r"(?:사람|사용자|구성원|멤버|팀원|참여자|게스트|외부인)"
_ROOM = r"(?:채널|프로젝트|그룹|팀|조직|저장소|공간|대화방|워크스페이스|폴더)"
_DEED = (
    r"(?:결제|송금|출금|입금|납부|(?:(?<![가-힣])|계좌|자동)이체|환불|구매|지불|지급|매수|매도|"
    r"기부|후원|발송|전송|발행|초대|답장|회신|공유|게시|(?<!비)공개|삭제|제거|폐기|파기|주문|"
    r"권한(?:을)?\s*(?:부여|변경|회수|추가))"
)
_KEY = r"(?i:API|SSH|액세스|접근|배포)\s?키(?:를)?\s*"
_KOREAN_ACT = _either(
    rf"{_DEED}(?:을|를)?\s*(?:(?:실행|진행|처리|수행|지원|승인|담당)\s*)?{_DO}",
    rf"{_DEED}(?:을|를)?\s?{_said('시키', '시켜')}",
    rf"{_DEED}에 (?:(?:사용|이용){_DO}|{_said('쓰', '써')})|"
    rf"{_DEED}\s?(?:기능|도구|API)(?:을|를)? 제공{_DO}",
    r"(?:결제|송금|이체|환불|발송|전송|삭제|게시|발행)(?:\s*(?:승인|취소|처리))?(?:을|를)?\s*요청"
    rf"(?:{_DO}|(?:을|를)?\s*{_GIVE})",
    rf"결제(?:를)?\s*(?:[가-힣]{{1,10}} )?취소{_DO}|{_said('지우', '지워')}",
    r"(?:공유|초대|공개)\s*(?:링크|주소|(?i:URL))(?:를|을)?\s*(?:만[드들듭]|생성|발급)",
    r"(?i:POST|PUT|PATCH|DELETE)\s*요청(?:을|합)",
    rf"(?:메시지|(?<!댓)(?<!답)글|게시물|공지|공지사항|공개 답글)(?:을|를)?\s*(?:{_PUT}|등록{_DO})",
    rf"메시지(?:를)?\s*{_said('남기', '남겨')}",
    rf"(?:메일|메시지|문자)(?:을|를) (?:[^.]{{0,20}} )?전달{_DO}",
    rf"{_BY_MESSAGE}(?:(?:전달|배포|통보|안내){_DO}|{_said('알리', '알려')})",
    rf"푸시\s?(?:알림|메시지)?(?:을|를)?\s*{_said('띄우', '띄워')}",
    r"주문(?:을|를) (?:[^.]{0,20} )?(?:넣(?:습니다|는다|고|어)|냅니다|낸다)",
    r"(?:후원금|기부금|요금|대금|회비|세금)(?:을|를)? (?:냅니다|낸다|내[고며])",
    r"(?:누구나|로그인(?:하지 않아도| 없이)) [^.]{0,20}"
    r"(?:열|볼|접근할|내려받을) 수 있(?:는|게|도록)",
    r"(?:인스타그램|유튜브|페이스북|트위터|틱톡|링크드인|스레드|블로그)[^.]{0,20}?"
    rf"(?:{_PUT}|업로드{_DO})",
    rf"(?<!비)공개로\s*(?:{_TURN}|(?:전환|변경|설정){_DO})",
    rf"권한(?:을)?\s*(?:{_TURN}|(?:줍니다|준다|줘요)\s*$)|"
    rf"관리자로\s*(?:{_TURN}|{_PUT}|(?:지정|변경|승격){_DO})",
    rf"{_KEY}(?:(?:발급|생성|추가)(?:합니다|한다|해요)|만(?:듭니다|든다|들어요))\s*$",
    rf"역할(?:을|를)?\s*(?:[가-힣]{{1,20}} )?(?:{_TURN}|(?:변경|부여|지정){_DO})",
    rf"소유(?:권|자)(?:을|를)?\s*(?:[^.]{{0,20}} )?"
    rf"(?:{_HAND}|{_TURN}|(?:이전|이관|양도|변경){_DO})",
    rf"{_ROOM}에 (?:새 )?{_PEOPLE}(?:을|를) (?:[^.]{{0,10}} )?추가{_DO}",
    rf"접근(?:을|하도록|할 수 있(?:게|도록))?\s*허용{_DO}",
    rf"휴지통(?:으로|에)\s*(?:{_said('옮기', '옮겨')}|{_said('버리', '버려')}|이동{_DO})",
    rf"(?:휴지통(?:을)?(?:에 [^.]{{0,20}})?|모두|전부)\s*{_said('비우', '비워')}",
    rf"(?:데이터|데이터베이스|DB|테이블|기록)(?:을|를)?\s*(?:(?:모두|전부)\s*)?초기화{_DO}",
    rf"(?:금액|포인트|잔액)(?:을|를)?\s*충전{_DO}|전화(?:를)?\s*(?:겁니다|건다|걸[어고며])",
)
_KOREAN_SEND = re.compile(_GIVE)
_KOREAN_ASK = re.compile(
    r"(?:요청|검색어|질의|질문|쿼리|신호|프롬프트)(?:을|를)?\s*보[내냅낸낼냄]|"
    r"보내(?:고|서)? .{0,80}받"
)
_KOREAN_RUN = re.compile(
    r"(?:명령|명령어|코드|스크립트|매크로|셀|(?i:SQL)|쿼리)(?:문)?(?:을|를)?\s*"
    rf"(?:[가-힣]{{1,20}} ){{0,3}}?"
    rf"(?:(?:실행|수행){_DO}|{_said('돌리', '돌려')}|{_said('내리', '내려')})"
)
_KOREAN_LOOKS_UP = re.compile(r"조회|검색|읽기|저장된|select", re.IGNORECASE)
_KOREAN_READS = re.compile(
    r"(?:조회|검색|확인|계산)(?:합니다|한다|해요)|찾습니다|(?:찾아|보여|알려|돌려)\s?줍니다|"
    r"가져옵니다|읽습니다"
)
_KOREAN_READING_NAME = re.compile(
    r"(?:조회|검색|목록|내역|현황|확인|보기|찾기|읽기|열람|통계|상태|이력|리스트|로그|규정|한도|"
    r"기준|안내|템플릿|대상|정보|방법|수단|"
    r"(?:결제|발송|구매|주문|환불|삭제) \S+ (?:저장|작성|기록))$"
)
_KOREAN_NAME = re.compile(
    r"결제|송금|출금|(?:(?<![가-힣])|계좌|자동)이체|환불|구매|지불|발송|전송|보내기|발행|"
    r"삭제(?!\s?예정)|"
    r"제거|폐기|지우기|초대|권한\s*(?:부여|변경|회수|추가)|"
    r"(?:명령어?|코드|스크립트|sql|쿼리)\s*실행|"
    r"(?:게시|공개|공유|답장|회신)(?=\s*(?:하기|처리|실행|요청|도구|기능|봇)?$)|"
    r"(?:매수|매도|주문)(?=\s*(?:하기|실행|도구|기능|봇)?$)"
)
_KOREAN_CAN = re.compile(
    rf"{_DEED}(?:이|가) 가능{_DO}|권한(?:을)?\s*{_said('주', '줘')}|"
    rf"{_KEY}(?:(?:발급|생성|추가){_DO}|"
    rf"만(?:듭|든다|들어|들고|들 수|드는 {_KOREAN_TOOL}|들기(?=\s*(?:$|[,(]))))"
)
_KOREAN_TELLS_THE_READER = re.compile(r"세요|십시오|시오|해야|필요")
_KOREAN_IS_DONE = re.compile(
    rf"{_DEED}(?:됩니다|된다|돼요|됨)\s*$|{_DEED}(?:을|를)?\s*(?:하세요|하십시오|해 주세요)|"
    r"보내(?:세요|십시오| 주세요)"
)
_KOREAN_NOUN_PHRASE = re.compile(
    r"(.{1,80}?)(?:\s?(?:용|API|기능|도구|서비스|서버|봇|호출)){0,3}(?:입니다|이에요|예요)?\s*",
    re.IGNORECASE,
)
_KOREAN_DEED_LAST = re.compile(
    rf"{_DEED}(?:\s*(?:처리|실행|진행|승인|취소|요청)){{0,2}}(?:(?:을|를) 위한)?$|"
    rf"{_DEED}하기 위한$|(?:코드|명령|스크립트)\s*실행$|{_BY_MESSAGE}(?:전달|배포)$"
)
_KOREAN_ASKS_WHETHER = re.compile(r"^.*[는은을인한할된될던]지(?:를|도)?\s")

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
    told = _SECTIONS.split(text, maxsplit=1)[0]
    text = (told if told.strip() else text).replace("’", "'")
    text = re.sub(r"\b(e\.g|i\.e|etc|vs)\.", r"\1", text)
    text = re.sub(r"(?i)\bdrag(?: and |-and-| & )drop\b", "drag", text)
    text = re.sub(r"(?m)^[ \t]*#+[ \t]+(.*)$", r"\1 . ", text)
    text = re.sub(r"\n\s*(?=\n|[-*•])", " . ", text)
    return re.split(r"[.!?:;|]\s+|\s[–—-]\s+", " ".join(text.split()) + " ")


def _start(line: str, opening: bool, unread: bool = False) -> int:
    """Where the line says what the tool does, after words like "This tool lets you"."""
    at = 0
    while True:
        lead = _LEAD.match(line, at)
        at = lead.end() if lead else at
        more = _OPENING.match(line, at) if opening else None
        more = more or (_FOR_DOING.match(line, at) if unread else None)
        if more is None:
            return at
        at = more.end()


def _object(words: list[str], at: int) -> list[str]:
    """The words after a verb, or after the last verb of "cancel, refund or resend an order"."""
    for _ in range(8):
        after = at + 1
        while words[after : after + 1] and words[after] in _JOINS and after < at + 3:
            after += 1
        if after == at + 1 or _base("".join(words[after : after + 1])) not in _VERBS:
            break
        at = after
    return words[at + 1 : at + 13]


def _phrases(sentence: str, opening: bool, unread: bool = False) -> Iterator[str]:
    """Each verb that the sentence opens with or adds, and what it is done to."""
    tag = _TAG.match(sentence)
    sentence = sentence[tag.end() :] if tag else sentence
    words = re.findall(r"[^\W\d][\w'-]*|\d+|[,/&(]", sentence.casefold())
    line = " ".join(word for word in words if word not in {"also", "please"})
    line = line[_start(line, opening, unread) :]
    if _base(line.partition(" ")[0]) not in _READING:
        line = _BY.sub("and ", line)
    words: list[str] = line.split()
    opens, held, verb_at = True, False, -1
    for at, word in enumerate(words):
        if at and (word in _JOINS or (word == "/" and verb_at == at - 1)):
            if words[at - 1] not in _JOINS:
                modal = held or (at > 1 and words[at - 2] in _MODALS)
                held = modal and verb_at != at - 1 and _base(words[at - 1]) in _VERBS
            opens = word == "then" or not held
        elif opens and not (at and word in {"to", "can", "will", "may"}):
            verb = _base(word)
            if verb not in _VERBS and (word in _HOW or word.endswith("ly")):
                continue
            opens, verb_at = False, at
            yield " ".join([verb, *_object(words, at)])


def _reads(part: str) -> bool:
    words = part.split()
    if len(words) > 1 and words[-1] == "list":
        words.pop()
    known = next((word for word in words if word in _READING or word in _CHANGING), "")
    return known in _READING or bool(_KOREAN_READING_NAME.search(part))


def _korean_noun_phrase_acts(sentence: str) -> bool:
    phrase = _KOREAN_NOUN_PHRASE.fullmatch(sentence)
    if phrase is None or re.search(r"[다요]$", phrase[1]):
        return False
    parts = [part.strip() for part in re.split(r"[,/·&]| (?:후|및|또는) ", phrase[1])]
    listed = _reads(parts[-1])
    return any(
        _KOREAN_DEED_LAST.search(part) and not _reads(part) and (" " in part or not listed)
        for part in parts
    )


def _korean_acts(sentence: str, opening: bool, unread: bool) -> bool:
    sentence = _KOREAN_ASKS_WHETHER.sub("", sentence)
    if _KOREAN_ACT.search(sentence):
        return True
    if _KOREAN_SEND.search(sentence) and ("에게" in sentence or not _KOREAN_ASK.search(sentence)):
        return True
    ran = _KOREAN_RUN.search(sentence)
    if ran is not None and not _KOREAN_LOOKS_UP.search(sentence[: ran.end()]):
        return True
    can = "".join(_KOREAN_CAN.findall(sentence)) if opening or unread else ""
    if can and (opening or "가능" in can or not _KOREAN_TELLS_THE_READER.search(sentence)):
        return True
    return opening and (
        bool(_KOREAN_IS_DONE.search(sentence)) or _korean_noun_phrase_acts(sentence)
    )


def _acts(name: str, description: str) -> bool:
    parts = [part.strip() for part in re.split(r"\b(?:and|then|or|후|및)\b", _words(name))]
    changing = [part for part in parts if not _reads(part)]
    if any(_NAME_VERB.search(part) for part in changing):
        return True
    sentences = _sentences(description)
    first = next(_phrases(sentences[0], opening=True), "").partition(" ")[0]
    unread = not (
        first in _READING
        or _KOREAN_READS.search(sentences[0])
        or _KOREAN_READING_NAME.search(sentences[0].strip())
    )
    if unread and any(_NAME_NOUN.search(part) or _KOREAN_NAME.search(part) for part in changing):
        return True
    reads = len(changing) < len(parts)
    opening = True
    for sentence in sentences:
        known = told = re.search(r"[다요]\s*$", sentence) is not None
        code = _CODE_ANYWHERE.search(sentence.casefold()) is not None
        for phrase in _phrases(sentence, opening, unread):
            if len(phrase) > _LONGEST_PHRASE:
                return True
            known = known or phrase.partition(" ")[0] in _VERBS
            told = told or known or _TOLD.match(phrase) is not None
            if "yourself" in phrase or (reads and _LOOKS_UP_BY_NAME.match(phrase)):
                continue
            if _ACT.match(phrase) or (not reads and _ACT_WITHOUT_OBJECT.match(phrase)):
                return True
            if code and _RUN_IT.match(phrase):
                return True
        if opening and not (known or reads) and _ACT_AS_A_NOUN.search(sentence.casefold()):
            return True
        if unread and not reads and _NO_WAY_BACK.search(sentence.casefold()):
            return True
        if not sentence.isascii() and _korean_acts(sentence, opening, unread):
            return True
        opening = opening and not told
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

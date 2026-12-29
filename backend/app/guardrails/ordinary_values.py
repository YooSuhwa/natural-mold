"""Tell text about a credential from the credential itself.

``password: str``, ``api_key = os.environ[...]``, ``비밀번호: 8자 이상``, ``?code=005930`` and
``/sk-hynix-posts-record-profit`` name a field, a rule, a public code or an article. Anything
not clearly one of those stays a secret.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Final, NamedTuple

Span = tuple[int, int]

MASKED_VALUES: Final = frozenset({"[비밀값]", "<redacted>"})
_HIDDEN = r"(?:\[비밀값\]|<redacted>)"
_MASKED: Final = re.compile(rf"[`*(]*{_HIDDEN}[`*)}}\]]*")
LABEL_NAMES: Final = r"password|passwd|비밀번호|패스워드|api[ _-]?(?:key|키)"
SETTING_NAMES: Final = r"AWS_SECRET_ACCESS_KEY|GOOGLE_APPLICATION_CREDENTIALS"
_NEXT_LABEL: Final = re.compile(rf"(?<![\w?&#])(?i:{LABEL_NAMES}|{SETTING_NAMES})[\"']?[ \t]*[:=]")
_SETTING: Final = re.compile(SETTING_NAMES, re.IGNORECASE)
_LONGEST_CALL: Final = 1_000
_LONGEST_NOTE: Final = 300
_LONGEST_HEAD: Final = 60

_CREDENTIAL_WORD: Final = re.compile(
    r"(?i:pass(?:word|wd|phrase|code)?|pwd|pw|secrets?|tokens?|credentials?|(?:api)?key)"
)
_CONFIG: Final = re.compile(
    r"(?:settings|config|cfg|conf|env|ENV|secrets|vault|\$_[A-Z]+|os\.(?:environ|getenv)"
    r"|process\.env|import\.meta\.env|Deno\.env)(?![A-Za-z_$])"
)
_SETTING_READ: Final = re.compile(rf"(?:{_CONFIG.pattern})[.\[(]")
_CONFIG_NAME: Final = re.compile(
    r"(?<![\w$.])(?:settings|config|cfg|conf|env|ENV|secrets|process\.env|import\.meta\.env)"
    r"(?:\??\.[A-Za-z_$][\w$]*)+"
)
_OBJECT: Final = re.compile(
    r"\$?(?:self|cls|this|req|request|ctx|context|form|data|body|payload|params|args|kwargs|options"
    r"|opts|props|state|values|user|account|creds|credentials|session|row|record|obj|app|client"
    r"|db|model)(?![A-Za-z_$])"
)
_FUNCTION: Final = re.compile(
    r"String|N?VARCHAR|Column|mapped_column|relationship|Field|field|SecretStr|str|getenv|input"
    r"|prompt|getpass|hash|encrypt|decrypt"
)

_DERIVED: Final = re.compile(r"(?i:hash(?:ed)?|digest|encrypted|cipher(?:text)?)")
_GENERIC: Final = re.compile(
    r"(?:Annotated|Mapped|Optional|Union|Final|ClassVar|Literal|Type|Promise|Option)[\[<]"
)

_NAME = r"[A-Za-z_$][A-Za-z_$]*"
_STEP = r"(?:\??\.|::|->)"
_QUOTED = r"\"[^\"\r\n]*\"|'[^'\r\n]*'"
_LOOKUP: Final = re.compile(r"(?:\.|->|::)(?:get|read|load|fetch|find|lookup)[A-Za-z_]*\(\s*\Z")
_SECTION: Final = re.compile(
    r"(?:\.|->|::)(?:get|read|load|fetch)[A-Za-z_]*\(\s*[\"'][a-z_.-]+[\"']\s*,\s*\Z"
)
_NAMED_ARGUMENT: Final = re.compile(r"(?<!getenv)(?<!environ\.get)\([^()=]*,\s*\Z")
_HOLDS_VALUE: Final = re.compile(
    r"pass|pwd|secret|token|key|cred|value|default|example|initial|const"
)
_LITERAL: Final = re.compile(r"\"([^\"\r\n]*)\"|'([^'\r\n]*)'")

_TYPE_NAME = (
    r"(?:str|string|bytes|bool|boolean|int|integer|number|object|any|unknown|varchar|char"
    r"|secretstr|secretstring|secretbytes|emailstr|none|null|undefined|nil)"
)
_ONE_TYPE = (
    rf"(?:(?i:{_TYPE_NAME})(?![\w-])"
    rf"|{_NAME}(?:\.{_NAME})*(?:\[(?:[^\[\]\"'\d]|\[[^\[\]\"'\d]*\])*\]"
    rf"|<(?:[^<>\"'\d]|<[^<>\"'\d]*>)*>))[?!]?"
)
_TYPE: Final = re.compile(rf"{_ONE_TYPE}(?:\s*\|\s*{_ONE_TYPE})*")
_TYPE_WORD: Final = re.compile(rf"(?i:\b{_TYPE_NAME}\b)")
_TYPE_CALL: Final = re.compile(r"(?:str|SecretStr|SecretBytes|String)\(")
_AFTER_TYPE: Final = re.compile(r"\s*(?:\Z|[(){}\[\]?:,;]|[가-힣])|\s+[|&#/-]")
_DEFAULT: Final = re.compile(r"\s*=(?!=)\s*")
_OPERATOR: Final = re.compile(r"[=>]+[ \t]*")
_OPERAND: Final = re.compile(r"(?:await|new)\s+")
_TOKEN: Final = re.compile(r"[^\s\"',;]+")
_SHOWN: Final = re.compile(r"(?<=`)[^\s`]+")
_CODE_SPAN: Final = re.compile(r"`([^`\r\n]+)`")
_NAME_IN_CODE: Final = re.compile(
    r"`(?:[A-Za-z]+(?:[-_.][A-Za-z]+)+`|[A-Za-z]+`[ \t]*[A-Za-z가-힣])"
)
_CALL_ARGUMENT: Final = re.compile(r"[A-Za-z_][\w.]*\([^()]*\Z")
_COMMENT: Final = re.compile(r"\s(?:#|//)[^\r\n]*")
_ADDRESS: Final = re.compile(r"\(?[A-Za-z][A-Za-z\d+.-]{0,31}://")
_SIZE = r"\d{1,3}[a-z]{1,2}"
_EMAIL = r"[\w.+-]+@(?:[\w-]+\.)+[A-Za-z]{2,}"
_KEY_SHAPE: Final = re.compile(
    rf"(?!\(?https?://|\\u[\dA-Fa-f]{{4}}|{_SIZE}(?:[/~-]{_SIZE})*[.,:]?(?![!-~])"
    rf"|[(<\[]?{_EMAIL}(?![\w@!#$%^&*]))"
    r"(?=[^A-Za-z]*[A-Za-z])(?=\D*\d)[!-~]{6,}"
)
_LATER_WORD: Final = re.compile(r"(?<![가-힣])([^\s\"',;→`가-힣]+)[가-힣]*")
_NAMES_ITS_VALUE: Final = re.compile(r"-{0,2}[A-Za-z_][A-Za-z_.-]*=")
_ON_ITS_OWN_LINE: Final = re.compile(
    r"(?:[ \t]*\r?\n){1,2}[ \t]*"
    r"(?:(?P<item>[*-][ \t]+[^\W\d_][^:\r\n]{0,20}:[ \t]+)|(?:[→>*•·:-]+|\d{1,2}[.)])[ \t]+)?"
    r"[`\"'*]*+(?P<value>[!-~]{5,}?[!#-&()+-_a-~])(?:[`\"'*]++[}\]]*[;,]?)?+"
    r"(?:(?:[ \t]+\(|\((?=[^()\r\n]{0,60}[가-힣]))[^()\r\n]{1,60}\)"
    r"|[ \t]*(?:입니다|이에요|예요)\.?)?[ \t]*(?=\r?\n|\Z)"
)
_BELOW = r"(?:[ \t]*\r?\n){1,2}(?:[ \t]*```[\w-]*[ \t]*\r?\n)?"
_LINE_BELOW: Final = re.compile(rf"{_BELOW}[ \t]*(?=\S)")
_HOST_WORD = r"(?:web|was|api|app|db|srv|server|host|node|vm|k8s|prod|prd|stg|dev|qa)"
_USE = r"(?:운영|개발|검증|시험|테스트|스테이징|임시|신규|새|기본|초기|공용)"
_PLACE_OF_USE = r"(?:서버|환경|계정|DB|콘솔|시스템|관리자|사용자)"
_STARTS_ITEM = (
    r"[ \t]*(?:[*•·-][ \t]+|\d{1,2}[.)][ \t]+|\|"
    rf"|[(\[]{_USE}[)\]]|{_USE}[^\W\d_]{{0,4}}(?:[ \t]{_PLACE_OF_USE})?[ \t]*[:=])"
)
_NEXT_ITEM: Final = re.compile(rf"(?:[ \t]*\r?\n){{1,2}}{_STARTS_ITEM}")
_ANY_ITEM: Final = re.compile(rf"{_BELOW}{_STARTS_ITEM}")
_TABLE_HEAD: Final = re.compile(
    rf"{_BELOW}[ \t]*\|(?P<heads>[^\r\n]*)\r?\n[ \t]*\|(?=[ \t:|]*-)[ \t:|-]++(?=\r?\n)"
)
_ROW_BELOW: Final = re.compile(rf"{_BELOW}[ \t]*\|")
_IN_ROW: Final = re.compile(r"\s*+\|?(?:(?P<cell>[^|\r\n]+)\|)*[ \t]*[\"'`*]*")
_ONLY_CELL: Final = re.compile(r"[\"'`*]*[ \t]*\|?[ \t]*(?=\r?\n|\Z)")
_MOST_ITEMS: Final = 200
_MOST_LABELS: Final = 4
_OPEN_QUOTE: Final = re.compile(r"[ \t]*([\"'])(?!\1)")
_AT_START: Final = re.compile(r"[\s\"'`*>•·-]*(?:\d{1,2}[.)][ \t]+)?[\"'`*]*")
_LEADS_TO_VALUE: Final = re.compile(
    r"(?:[→`]|(?<![^\s=-])>"
    r"|(?:값|비밀번호|비번|암호|패스워드|(?<!단축)키)(?:[은는]|[ \t]*[:=|])"
    r"|(?:비밀번호|비번|암호|패스워드)[ \t]"
    r"|(?i:\b(?:value|pass(?:word|phrase)?|pwd?|secret|token|key))(?:[ \t]+is|[ \t]*[:=|]))\s*\Z"
)
_NAMES_USE: Final = re.compile(
    rf"(?:\A|[\s(\[,/|]){_USE}(?:용|은|는)?[)\]]?(?:[ \t]*[:=|])?\s*\Z"
    rf"|(?:\A|[\s(\[|]){_USE}[ \t]{_PLACE_OF_USE}[ \t]*[:=|]\s*\Z"
)
_SETS_APART: Final = (":", "=", "|", "(", "-")
_ITEM_NAME = r"(?:[^\W\d_]|\d{1,3}[가-힣])[^:|\r\n]{0,20}?"
_ITEM: Final = re.compile(
    rf"\s*+(?:(?:[*•·-]|\d{{1,2}}[.)])[ \t]+{_ITEM_NAME}:|\|?[ \t]*{_ITEM_NAME}:?[ \t]*\|)[ \t]*"
)
_ITEM_LEAD: Final = re.compile(
    rf"\s*+(?P<mark>(?:[*•·-]|\d{{1,2}}[.)])[ \t]+)?[\[(]?(?P<name>{_ITEM_NAME})[\])]?[ \t]*"
    r"(?:\([^()\r\n]{1,60}\)[ \t]*)?(?P<apart>[:=(/–-]?)[ \t]*[\"'`*]*"
)
_HEADING = (
    rf"[ \t]*+(?:[^\w\s|-]++[ \t]*+)?(?P<heading>{_ITEM_NAME})"
    r"[ \t]*+[^\w\s|:.]*+(?<![다요])[ \t]*+"
)
_HEADS_MORE: Final = re.compile(rf"{_BELOW}{_HEADING}(?={_NEXT_ITEM.pattern})")
_MAY_HEAD_MORE: Final = re.compile(rf"(?:[ \t]*\r?\n){{1,2}}{_HEADING}(?:\r?\n[ \t]*)?\r?")
_NEXT_LINE: Final = re.compile(r"[ \t]*\r?\n[ \t]*\S")
_NAMED_BELOW: Final = re.compile(rf"{_BELOW}[ \t]*{_ITEM_NAME}[ \t]*[:=]")
_FORM_LINE: Final = re.compile(
    rf"(?P<indent>[ \t]*)(?P<mark>(?:[*•·-]|\d{{1,2}}[.)])[ \t]+)?{_ITEM_NAME}[ \t]*"
    r"[:=](?!//)[ \t]*\S"
)
_ENDS_LINE: Final = re.compile(r"[\"'`*)\]]*[ \t]*(?:\([^()\r\n]{0,60}\)[ \t]*)?(?:\r?\n|\Z)")
_OTHER_THING: Final = re.compile(
    r"(?:호스트|서버|주소|모델|인스턴스|계정|아이디|사용자|메일|담당자?|기기|장비|티켓|요청|경로|파일|링크"
    r"|리전|클러스터|노드|도메인|포트"
    r"|(?i:host(?:name)?|server|url|endpoint|address|model|instance|account"
    r"|user(?:name)?|e?mail|owner|region|cluster|node|domain|port|bucket|branch|tag|version|path|file"
    r"|project|org(?:anization)?|device))[ \t]*[:|][\s|]*\Z"
)
_KNOWN_BY_CODE: Final = re.compile(
    r"(?:시리얼|일련|단축키|(?<!비밀)번호|(?<![A-Za-z])ID|S/N|MAC|IMEI|SSID|UUID"
    r"|모델명?|기종|규격|사양|품[명목]|펌웨어|BIOS"
    r"|이름|버전|태그|워크스페이스|채널|버킷|송장|(?<!스)위치|커밋|해시|체크섬|빌드|이미지"
    r"|(?:제품|자산|상품|부서|지점|거래처)[ \t]?코드"
    r"|(?i:serial|mac|uuid|imei|ssid|firmware|workspace|channel|commit|digest|checksum|build|image"
    r"|(?<![a-z])(?:id|no|number)))"
    r"(?:[ \t]?(?:번호|주소|넘버|명|(?i:no\.?|number|address)))?[ \t]*[:|=][\s|]*\Z"
)
_OF_ANOTHER: Final = re.compile(
    r"(?:(?!관리|방문)[가-힣]{2}자|담당|문의처?|연락처|계정|아이디|부서|소속|[사학]번|서버|호스트|기기|장비"
    r"|기종|모델|티켓|봇|역할|권한|계정[ \t]?과목"
    r"|(?i:owner|user(?:name)?|account|host(?:name)?|server|model|ticket|role|bot|[a-z]+ by))"
    r"(?:[ \t]?(?:명|이름|주소|번호))?[ \t]*[:|=][\s|]*\Z"
)
_OF_ONE_WORD: Final = re.compile(
    r"(?<![^\W_])(?<![^\W_][ \t])(?:[제상]품|주문|교재|과정|과목|자료|책임|검토|승인|납기"
    r"|주최|주관|진행|장소|안건)[ \t]*[:|=][\s|]*\Z"
)
_HAS_A_CODE: Final = re.compile(r"(?:[제상]품|주문|교재|과정|과목|자료|문서)[ \t]*:?[ \t]*\Z")
_CODE: Final = re.compile(
    r"(?=.{4,14}\Z)(?!.*20[0-3]\d(?!-\d))[A-Z]{1,5}-?\d{2,6}[A-Z]{0,4}(?:-[A-Z\d]{1,6})*"
)
_NAMES_PLACE: Final = re.compile(
    r"(?:이?메일|(?:대여|반납)[ \t]+PC"
    r"|[^\s:|]+[ \t]+(?:서버|장비|기기|노드|클러스터|부서|권한|역할|봇"
    r"|(?i:server|node|cluster)))[ \t]*"
)
_NAMES_NO_PLACE: Final = re.compile(
    r"(?:대상|접속|요청|신청|배포|적용|해당|작업|연결|원본|이전|담당|점검|관련|신규|기존|교체|대여"
    r"|반납)[ \t]"
)
_NAMES_ACCOUNT: Final = re.compile(
    r"(?:계정|아이디|[사학]번|(?i:account|user[ _-]?name|login))(?:[ \t]?(?:명|이름))?[ \t]*:\Z"
)
_ACCOUNT: Final = re.compile(r"[a-z\d.@_\\-]+|[A-Z\d.@_\\-]+")
_ADMINS: Final = re.compile(
    r"(?:(?:최고|슈퍼|시스템)?[ \t]?관리자|운영자|마스터|(?i:admin(?:istrator)?|root|master))"
)
_USERS: Final = re.compile(
    r"(?:(?:일반|공용|외부)[ \t]?)?(?:사용자|이용자|접속자|작업자|개발자)|(?:일반|공용)[ \t]?계정"
    r"|(?i:(?:(?:normal|regular|standard|read-only)[ \t])?user)"
)
_NAMED: Final = re.compile(
    r"(?:[,/|(→]|\.(?=\s)|\s-\s)\s*[^\W\d_][^,;/|:=(→]{0,20}[ \t]*[:|=][\s|]*\Z"
)
_SET_TO: Final = re.compile(r"[(\[]?([A-Za-z][A-Za-z_.-]*)=")
_FOR_USE: Final = re.compile(
    r"(?i:new|temp(?:orary)?|value|prod(?:uction)?|dev|stg|staging|default|initial)"
)
_OWN_ITEM: Final = re.compile(r"([ \t]*)(?:[*•·-]|\d{1,2}[.)])[ \t]+")
_ITEM_BELOW: Final = re.compile(rf"(?:[ \t]*\r?\n){{1,2}}{_OWN_ITEM.pattern}")
_FENCE_BELOW: Final = re.compile(r"(?:[ \t]*\r?\n){1,2}[ \t]*```[\w-]*[ \t]*(?=\r?\n)")
_EXAMPLE: Final = re.compile(r"(?:예시?|보기)[ \t]*[):]\s*\Z|(?i:e\.g\.),?\s*\Z")
_HOST = r"[A-Za-z][\w./-]*"
_COMMAND = (
    r"(?:show?|sh|ena?|enable|conf(?:ig(?:ure)?)?|int(?:erface)?|exit|end|no|wr(?:ite)?|copy|ping|reload"
    r"|hostname|vlan|ip|do|disp?(?:lay)?|sys(?:tem-view)?|quit|log(?:in|out)|clear|(?:un)?debug|undo"
    r"|ter(?:m(?:inal)?)?|get|set|exec(?:ute)?|diag(?:nose)?|dir|more|telnet|ssh|trace(?:route)?"
    r"|shut(?:down)?|username|line|router|switchport|access-list|request|edit|commit|save|select|use"
    r"|ls|cd|cat|pwd|whoami|su|sudo|ipconfig)"
)
_DEVICE = r"(?:sw|switch|rtr|router|core|edge|dist|leaf|spine|fw|gw|asa|srx|fgt|vpn|wlc|nexus)"
_PROMPT: Final = re.compile(
    r"(?:\([\w.-]+\)[ \t]?)?\[?[a-z_][\w.-]*@(?=[\d.-]*[A-Za-z])[\w.-]+(?:\([\w-]+\))?"
    r"(?:[: ][^\r\n#$%>]{0,80})?\]?[#$%>](?=[ \t]|\r?\n|\Z)"
    r"|(?:[a-z]*sh-\d[\d.]*)?\$(?=[ \t]|\r?\n|\Z)|[a-z]*sh-\d[\d.]*#(?=[ \t]|\r?\n|\Z)"
    r"|[A-Za-z]:\\[^\r\n>]{0,80}>"
    rf"|<{_HOST}>[ \t]*(?:{_COMMAND}(?=[ \t]|\r?\n|\Z)|(?=\r?\n|\Z))"
    rf"|{_HOST}\([\w-]+\)[ \t]?[#>]"
    rf"|{_HOST}[ \t]?[#>][ \t]*{_COMMAND}(?=[ \t]|\r?\n|\Z)"
    r"|(?:[A-Z][A-Z\d]*(?:-[A-Z\d]+)+"
    rf"|(?![\w.-]*\d{{4}})(?i:(?:[a-z]+[-_]){{0,3}}{_DEVICE}(?![a-z]{{3}}))[\w.-]*)"
    r"[#>](?=[ \t]*(?:\r?\n|\Z))"
)
_HAS_SYMBOL: Final = re.compile(r"[!$^*]|\A[^/?=]*[&%]")
_UNLIKE_A_NAME: Final = re.compile(
    rf"{_HAS_SYMBOL.pattern}|\A(?=\D*\d)(?=[^a-z]*[a-z])(?=[^A-Z]*[A-Z])"
    r"(?:[A-Za-z\d]{16,}|[\w-]*[@#][\w@#-]*)\Z"
)
_HELD_BELOW = (
    r"(?:비밀번호|비번|암호|패스워드|키|값|문자열|내용|내역|목록|리스트|표|정보|현황|것"
    r"|계정으로[ \t]?(?:로그인|접속))"
)
_HELD_BELOW_IN_ENGLISH = (
    r"(?:passwords?|passphrases?|secrets?|tokens?|keys?|values?|credentials?|strings?|ones?|lists?"
    r"|tables?|details?|info(?:rmation)?)"
)
_THING_LISTED = (
    r"(?:서버|지점|부서|계정|사용자|시스템|환경|서비스|장비|기기|사이트|팀|층|회사|고객사?|업체|매장"
    r"|본부|지역|프로젝트|제품|앱|용도|유형|종류|그룹|권한|역할|노드|호스트|담당자?|직원|개인|기관|호실|회선"
    r"|채널|모델|항목|단계)"
)
_SEE_LIST = (
    r"(?:아래|다음|하단|하기|(?<![가-힣])표|목록|리스트)(?:[ \t]+(?:항목|사항))?"
    r"[를을]?[ \t]+참[고조]"
)
_IN_RULE = r"(?:포함|넣|섞|이상(?![ \t]*[없무]))"
_KIND = r"(?:영문|숫자|문자|기호)"
_SO_MANY = r"[ \t]*(?:(?:최소|적어도)[ \t]*)?(?:\d|한[ \t]|하나)"
_DONE = r"(?:[했었았였됐꿨졌눴렸냈뒀](?:습니다|어요)|드립니다|드려요|완료)"
_EACH = (
    rf"(?:(?<=[에게][ \t])|(?!각각(?:{_SO_MANY}[^\s,.(]{{0,4}})?[ \t]*(?:필[요수]|조합)))"
    rf"(?:(?<!{_KIND}[ \t])(?<!{_KIND}[을를이가은는][ \t])|(?!각각{_SO_MANY}))"
    rf"각각(?:(?![^,.(\r\n]{{0,12}}{_IN_RULE})"
    rf"|(?=(?:(?!정책|규[칙정]|기준|조건)[^\r\n]){{0,60}}?{_DONE}))"
)
_POINTS_BELOW: Final = re.compile(
    r"(?:아래|다음|하단|하기)(?:(?:와|과|에서?|로|의|처럼|대로)(?![가-힣])"
    r"|[ \t]*(?:같|[.:→↓]|\)?\Z)|[ \t]+(?:확인|기재|첨부|공유(?!기))"
    rf"|[ \t]+(?:(?!\S*[은는이가도만][ \t])\S+[ \t]+){{0,3}}?{_HELD_BELOW})"
    rf"|{_SEE_LIST}|[가-힣]별(?:로)?(?![가-힣])|(?:{_THING_LISTED})마다(?![가-힣])|{_EACH}|각기|제각각"
    rf"|{_HELD_BELOW}(?:입니다|이에요|예요)?\)?[ \t]*[.:↓]?\Z"
    r"|(?i:\bas follows\b|\bfollowing[ \t]*(?:[.:]|\Z)|\bper[- ][a-z]+\b"
    r"|\b(?:following|(?:here|these) (?:are|is))[ \t]+(?:[a-z]+[ \t]+){0,2}?"
    rf"{_HELD_BELOW_IN_ENGLISH}\b"
    r"|(?:\A|[^\w\s]|\b(?:see|as|is|are|it|shown|listed|given|found|written"
    rf"|{_HELD_BELOW_IN_ENGLISH}))[ \t]*\bbelow\b)"
)
_LIST_BELOW = rf"{_BELOW}[ \t]*(?:[*•·-][ \t]|\d{{1,2}}[.)][ \t]|\|)"
_HEADS_LIST: Final = re.compile(
    rf"[(\[]?(?:(?:{_THING_LISTED}별(?:로)?|표"
    r"|(?:아래|다음|하단|하기)(?:에|로|와|과)?(?:[ \t]+[가-힣]{1,8}){0,6}"
    r"|(?:초기|기본|임시|설정|현재|기존|변경|이전|최종|신규|개별|표준|지정|출고|세팅|관리|적용|발급)값"
    r"|(?i:(?:see |listed )?below|(?:the )?following|as follows|per[- ][a-z]+))"
    r"(?:[ \t]+[가-힣]{1,5})?[)\]]?[ \t]*+[.:↓-]?(?=[ \t]*+\r?\n)"
    r"|(?P<unlisted>[가-힣]{1,6}별(?:로)?|목록|리스트)"
    rf"(?:[ \t]+[가-힣]{{1,5}})?[)\]]?[ \t]*+[.:↓-]?(?={_LIST_BELOW}))"
)
_LISTS_NAMES: Final = re.compile(
    r"(?:계정|사용자|대상자?|서버|장비|기기|직원|시스템)[ \t]*(?:목록|리스트|현황|명단)"
    r"|(?:대상|요청|신청|[가-힣]자)[ \t]*(?:계정|사용자|서버|장비|기기)?[ \t]*"
    r"(?:정보|내역|현황|목록|명단)(?:입니다)?[ \t]*[.:]?[ \t]*\Z"
    r"|대상은[ \t]|(?:계정|사용자)[은는][ \t]+(?:아래|다음)[와과][ \t]*같(?!이)"
)
_RECORD = (
    r"(?:(?:[a-z]+[-_ ])?(?:id|uuid|commit|digest|checksum|etag|sha\d*|revision|build|image)"
    r"|ref|trace|span)"
)
_LEADS_TO_NUMBER: Final = re.compile(
    r"(?:모델|기종|제품|장비|티켓|이슈|요청|품번|시리얼|사번|(?<!비밀)번호)"
    r"(?:명|은|는)?[ \t]*:?[ \t]*\Z"
)
_MODEL_NUMBER: Final = re.compile(r"[A-Z]{1,4}-?[A-Z]?\d{2,5}[A-Z]{0,2}")
_LEADS_TO_RECORD: Final = re.compile(
    rf"(?:(?<![A-Za-z])(?:(?i:{_RECORD})|[a-z]+I[dD])|커밋|해시|이미지|빌드|버전)"
    r"[은는]?[\"'`]?\s*[:=#]?\s*(?:W/)?[\"']?\Z"
)
_RECORD_GIVEN: Final = re.compile(rf"(?:[\w./-]+@)?(?:(?i:{_RECORD})|[a-z]+I[dD])[:=]")
_CHANGED = (
    r"(?:변경|재설정|초기화|발급|교체|갱신|설정)\s?"
    r"(?:완료|함|됨|했습니다|했어요|되었습니다|됐습니다)"
)
_RENEWED: Final = re.compile(rf"{_CHANGED}(?:[ \t]*[→|:>-]+|\s*[→>]+)[ \t]*(?:{_USE}[ \t]+)?\Z")
_MAY_LIST_BY_USE: Final = re.compile(rf"(?:{_CHANGED}\.?|{_HIDDEN}[^\r\n]*)[ \t]*\Z")
_HOLDS_PASSWORDS: Final = re.compile(
    r"(?:비밀번호|비번|암호|패스워드|(?i:\b(?:pass(?:word|phrase)?|pwd?)))[ \t]*(?:\||\Z)"
)
_NEWLY_GIVEN: Final = re.compile(
    rf"(?:{_DONE}|놨(?:습니다|어요)|완료(?:함|됨|입니다)|(?i:\b(?:changed|updated|reset|rotated|issued))"
    r"|(?:변경|교체|갱신|초기화|발급|재설정|임시|신규|공유)(?:함|됨|합니다|입니다)?)"
    r"[.!]?[ \t]*(?:\([^()\r\n]{1,60}\)[ \t]*)?\Z"
)
_STATES_RULE: Final = re.compile(
    r"\d[ \t]*자|조합|혼[합용]|(?:숫자|문자|기호|영문)[^\r\n]{0,8}포함"
)
_ACCOUNT_BY_USE: Final = re.compile(
    rf"(?:[ \t]*\r?\n){{1,2}}[ \t]*(?:(?:[*•·-]|\d{{1,2}}[.)])[ \t]+)?[(\[]?{_USE}[ \t]?"
    r"(?:계정|사용자)"
)
_LISTED_BY_USE: Final = re.compile(
    rf"(?:[ \t]*\r?\n){{1,2}}[ \t]*(?:(?:[*•·-]|\d{{1,2}}[.)])[ \t]+)?[(\[]?{_USE}"
    rf"(?:용|계|자|{_PLACE_OF_USE})?"
    rf"(?![가-힣]|[ \t]+(?:서버|장비|기기|노드)[ \t]*:[ \t]*"
    rf"(?:{_HOST_WORD}[a-z]*-?\d|[a-z]+-?\d{{1,2}}(?=[\s,)]|\Z)))"
)
_SENT_TO: Final = r"[ \t]*(?:보[내냈낼]|전달|공유|안내|발송|이동|옮)"
_HANDED_OVER: Final = re.compile(
    rf"(?<!:)\s*(?:(?:으로|로)(?![가-힣]|{_SENT_TO})|(?:입니다|이에요|예요|임)(?![가-힣])"
    r"|\Z|[|→`(\"'\\\r\n#;])|\s+/\s|,\s*(?=[가-힣])"
)
_ABOUT_ITS_FORM: Final = re.compile(
    r"(?:방법|(?:저장|보관|관리|인증|암호화|해시|로그인|접속|연동)[ \t]?방식|알고리즘|암호화|해시"
    r"|규격|표준|프로토콜|라이브러리|형식|(?<!스)위치|경로|이름|버전|대상|환경"
    r"|도구|제품|모델|사양|주소|길이|기간|색|(?i:algorithm|method|format|location|name|version|type))"
    r"[을를이가은는]?[ \t]*"
    r"(?:[가-힣]{1,6}[ \t]?(?:완료|예정)?|(?i:changed|moved|switched)(?: to)?)?"
    r"[ \t]*[→|>:(-]+[ \t]*\Z|[→>][^→>\r\n]{1,20}[ \t]>[ \t]*\Z"
)
_KNOWN_BY_NUMBER: Final = re.compile(
    r"(?=[a-f\d]{7,40}(?![A-Za-z\d_-]))(?=[a-f]*\d+[a-f]+\d|\d*[a-f]+\d+[a-f])[a-f\d]+"
    r"\s*(?:서버|버전|브랜치|커밋|릴리스|배포|이미지)"
    r"|[A-Z]{1,5}-?\d{3,6}\s*(?:오류|에러|티켓|이슈)(?!\s*없)"
)
_STATES = (
    r"전달|완료|실패|예정|대기|협의|검토|준비|미발급|재발급|작성|승인|복사|신고|신청서?|미사용|연동|강화|구분|화면"
    r"|방식|경우|대/소문자|목록|현황|내역|이력|일정|절차|정리|접속|정보|다름|상이"
)
_STATED: Final = re.compile(rf"{_STATES}|누락|오류|일치")
_SENDS_TO_LIST: Final = re.compile(rf"[^\r\n]*{_SEE_LIST}[가-힣]*(?:[ \t]+[가-힣]+)?\.?")
_COUNTED: Final = re.compile(
    r"(?:(?:[금가세총잔]|청구|결제|지급|수령|환급|정산|미납|공제|할인|승인|계약|누적|이체|대출|거래|이용"
    r"|[매출입][출금입])액|(?:단|정|원|공급|견적|할인|판매)가|(?:부가(?:가치)?|소득|주민|법인|재산)세"
    r"|(?:배송|설치|관리|운영|유지|보수|교육|인건|재료|통신|교통|출장|광고|제작|공사)비"
    r"|(?:수수|사용|이용|임대|임차|보험|구독)료|(?:요|잔|대|원|보증|계약|지원|상여|퇴직|적립)금"
    r"|[합소총]계|가격|비용|예산|매출|이익|기본급|급여|상여|수당|식대|이자|수량|인원|방문객|용량|크기|계좌"
    r"|(?:국민|퇴직|개인|기초)연금|(?:건강|고용|산재|사회|요양)보험"
    r"|[가-힣](?:[ \t]|[가-힣]{2})수|[건횟개매점자]수"
    r"|(?:회원|직원|고객|학생|환자|관중|관객|가구|세대|인구|좌석|계정|재고|문서|파일|댓글|세션"
    r"|조회|노출|클릭|전환|유입|이탈|방문|접속|이용|사용|호출|요청|응답|처리|실행|반복|오류|발송|도달"
    r"|설치|등록|가입|탈퇴|구독|신청|예약|참석|참여|응시|합격|주문|판매|반품|공유|추천|재생|시청|리뷰|투표"
    r"|결제|입고|출고|불량|차량|배송|득표|사원|부품|객실|저장|응모|검사|통화|단어|대출)수"
    r"|(?i:amount|total|price|cost|count|size|iterations?|rounds?))[ \t]*"
    r"(?:\([^()]*\))?\Z"
)
_COUNT_OR_CALL: Final = re.compile(r"\d*000|1[568]\d{6}")
_LONGEST_LEAD: Final = 40
_AROUND: Final = "*()[]{}<>.:"
_NUMBER_GIVEN: Final = re.compile(r"(?!0\d{8}|(?:19|20)\d\d[01]\d[0-3]\d\Z)\d{6,12}")
_WORD_OR_NUMBER: Final = re.compile(
    r"[A-Za-z]+\d{0,4}|[A-Z]+\d{0,10}|\d{1,8}[A-Za-z]{0,3}|[0-9a-f]{7}|(?:\d\dT)?\d\d(?::\d\d){0,2}Z?"
    r"|\d{1,4}(?:bytes?|bits?|chars?|days?|hours?)"
    r"|[A-Za-z]+:(?:\d+|[a-z]+\d{0,2})|(?i:pr|mr|issue|ticket)#\d+|[a-z]{1,5}#L\d+|[a-z]{2,12}#\d{1,3}"
)
_JOINT: Final = re.compile(r"[-_+./?&~=()\[\]]+")
_LONGEST_NAME: Final = 11
_HUMP: Final = re.compile(r"[A-Z]+[a-z]*|[a-z]+")
_UNSPEAKABLE: Final = re.compile(r"(?i:[b-df-hj-np-tv-xz]{3,})")
_REFERENCE: Final = re.compile(
    r"[~.]*/.*|.*/.*/.*|.*(?:\d\.\d|[:#(]\d).*|.*\.[a-z]{2,5}|20\d\d-[\dW-].*"
    r"|(?:INC|CHG|REQ|RITM|PRB|TASK)\d{7,10}|(?i:table|section|figure|chapter|appendix|page)[-.]?\d.*"
    r"|(?:[A-Za-z_][A-Za-z_.(-]*|[A-Z][A-Z\d]*_[A-Z\d_]*)=.*"
)
_NUMBERED: Final = re.compile(
    r"(?:ARIA|SEED|LEA|DES|DH|ECC|CRC|PS|RFC|ISO|IEC|IEEE|NIST|FIPS|KS|CVE|CWE|TLS|SSL|WPA|PKCS"
    r"|HTTP|KB|PR|MR|TASK|CR|SR|WO|REQ|INC|CHG|BUG|CASE)(?!20[0-3]\d\Z)\d+"
    r"|[A-Z]+\d?(?:-[A-Z\d]+)*-(?!20[0-3]\d\Z)[A-Z\d]+|[A-Z]{2,5}20[0-3]\d-\d{3,5}"
    rf"|(?=(?:[a-z]++\d?-)*{_HOST_WORD}\d?-)"
    r"(?:[a-z]++\d?-)++\d{1,2}|(?:[a-z]++\d?-){2,}+0\d"
)
_VERSIONED: Final = re.compile(
    r"(?i:android|ios|macos|java|jdk|node|python|php|redis|mysql|mariadb|postgres(?:ql)?|oracle"
    r"|mongodb|kafka|tomcat|nginx|chrome|office|microsoft|openssl|rhel|ubuntu|gitlab|jenkins"
    r"|tibero|cubrid|altibase|mssql|valkey|elasticsearch|opensearch|rabbitmq|cassandra|webtob|jeus"
    r"|weblogic|websphere|sharepoint|netbackup|rocky(?:linux)?|centos|debian|solaris|esxi|vsphere"
    r"|kerberos|iphone|ipad|galaxy|fortigate|srx)[-_]?(?!123|000|111)(?:\d{1,3}|20[0-3]\d)[A-Za-z]?"
    r"|(?i:room)[-_]?\d{3,4}|[A-Z]{2}-[A-Z]\d{3}[A-Z]?"
    r"|[A-Za-z_]+[vV]\d{1,2}|(?:enable|disable|require|allow|use|is|has)[A-Z][A-Za-z]*\d{0,2}"
)
_RESOURCE: Final = re.compile(
    r"(?:[a-z\d-]+\.)+(?:com|net|org|io|kr|tech|internal|local)(?::\d{2,5})?"
    r"|(?:i|ami|sg|vpc|subnet|vol|snap|eni)-[\da-f]{8,17}|[a-z][a-z\d-]*-[\da-f]{8,10}-[a-z\d]{5}"
    r"|[a-z][\w.-]*:\d{1,3}(?:\.\d)?[bm](?:-[\w.-]+)?"
    r"|[a-z]\d[a-z]{0,3}\.(?:nano|micro|small|medium|metal|\d{0,2}x?large)"
)
_ALGORITHM = (
    r"(?:base(?:16|32|58|62|64|85)(?:url|hex)?|aes-?(?:128|192|256)|rsa-?(?:1024|2048|3072|4096)|[ehpr]s-?(?:256|384|512))"
    r"(?:[-_]?(?:gcm|cbc|ctr|sha\d{0,3}))*|(?:ed|x|curve)(?:25519|448)|md5_?crypt|salsa20"
    r"|(?:hmac-?)?sha-?\d{1,3}(?:with(?:rsa|ecdsa|dsa)|_?crypt)?|bcrypt(?:_?sha\d{3}|\d{1,2})"
    r"|x?chacha20(?:-poly1305)?|blake[23][bs]?|whirlpool(?:512)?|(?:secp|prime)\d{3}[krv]\d"
    r"|(?:tls|ecdhe?|dhe)[-_][\w-]+[-_]sha\d{3}"
)
_STANDARD = (
    r"pkcs-?\d{1,2}(?:v\d{1,2})?|x\.?509(?:v\d)?|fips-?\d{3}(?:-\d)?|pci-?dss-?v?\d|http/[123]"
    r"|iso(?:/iec)?-?(?:8601|9001|14001|2\d{4}|42001)(?:-\d)?|(?:nist-?)?(?:sp-?)?800-\d{2,3}[a-z]?"
    r"|webauthn\d|oauth2(?:client|server|token|login|proxy)?|log4j2?(?:-\d+(?:\.\d+)+)?"
    r"|windows(?:-?server)?-?(?:\d{1,2}|20[0-3]\d)|(?:apps/)?v\d(?:alpha\d|beta\d)?"
)
_MEASURE: Final = re.compile(
    r"(?i:(?:[1-4]q|q[1-4]|fy|[12]h|h[12])[-_/]?(?:20)?\d\d|20\d\d[-_/]?(?:q[1-4]|[1-4]q|h[12]|[12]h)"
    r"|\d{3,5}x\d{3,5}|[a-z_]+=\d+\^\d+|(?:super|meta|fn)(?:\+(?:[a-z]|f?\d{1,2}|[a-z]{3,5})){1,3}"
    r"|(?:ctrl|alt|shift|cmd|win|option)(?:[+-][a-z\d]{1,8}){1,3}|\d{1,4}(?:days?|hours?|min(?:ute)?s?|sec(?:ond)?s?|chars?|bytes?|bits?)"
    rf"|k8s-?v?\d(?:\.\d+)+|t(?:el)?\.?0\d{{1,2}}-\d{{3,4}}-\d{{4}}|{_ALGORITHM}|{_STANDARD}"
    r"|(?:[a-z\d-]+\.)+[a-z]{2,6}/[\w./-]*)"
    r"|@?[a-z][\w.-]*(?:/[\w.-]+)?@[\^~]?\d+(?:\.\d+)+"
    r"|\#(?:[\dA-Fa-f]{3,8}|/[\w/.-]+|[a-z]+(?:[-_][a-z\d]+)+)"
)
_PATTERN: Final = re.compile(r"\A[*()\[\]{}<>.:]*\^[(\[]|\[\^?(?:[A-Za-z\d]-[A-Za-z\d]|\\[dws])")
_CLOSED: Final = re.compile(r"[)\]}>\"'`,;:.!?/|]*(?:[)\]}]\.[A-Za-z_$]\S*|[-=]>\S*)?")
_LIST: Final = re.compile(rf"\[\s*(?:{_QUOTED})(?:\s*,\s*(?:{_QUOTED}))*\s*,?\s*\]")
_NOTHING: Final = re.compile(r"(?:\\[nrt]|[*• \\-])*")
_BLOCK: Final = re.compile(r"[|>][+-]?")
_SERVICE_KEY = (
    r"(?<![A-Za-z\d_])(?:sk-[A-Za-z\d_-]{20}|sk_live_[A-Za-z\d]{20}|gh[opsu]_[A-Za-z\d]{30}"
    r"|glpat-[A-Za-z\d_-]{10}|xox[abprs]-[A-Za-z\d-]{10}|ya29\.[A-Za-z\d_-]{10}"
    r"|tvly-[A-Za-z\d-]{24}|AIza[A-Za-z\d_-]{35}|(?:AKIA|ASIA)[A-Z\d]{16}"
    r"|\d{6,12}:[A-Za-z\d_-]{30})|://[^\s:/@]{0,64}:[^\s/@]+@"
)
_NAMES_RECORD: Final = re.compile(
    r"(?:코드|서명|지문|문서|회의록|페이지|보드|시트|폴더|양식|배포|릴리스|롤백|리비전|추적|트레이스|세션|실행|작업"
    r"|모듈|클래스|라이브러리|패키지"
    r"|(?i:hash|signature|fingerprint|page|board|doc(?:ument)?|sheet|deploy(?:ment)?|release|rollback"
    r"|revision|trace|session|run|job|module|class|package))"
    r"(?:[ \t]?(?:값|명|이름|번호|지점|(?i:id)))?\Z"
)
_NUMBERED_ID: Final = re.compile(r"[*(\[]*[a-z]{2,12}[_-]")
_READABLE: Final = re.compile(
    r"[A-Z](?=[a-z]*[aeiouy])(?![a-z]*[b-df-hj-np-tv-xz]{4})[a-z]{4,}"
    r"|[A-Za-z]{2,}(?:19|20)\d\d[A-Za-z]{1,4}\Z"
)
_MASKED_BELOW: Final = re.compile(rf"{_BELOW}[^\r\n]{{0,300}}?(?:{_HIDDEN}|{_SERVICE_KEY})")
_BETWEEN_STRINGS: Final = re.compile(r"[\s\\,()\[\]{}]*")
_ESCAPED_QUOTE: Final = re.compile(r"\\[\"'](?![\s,;)\]}\"']|\Z)(?:[^\"'\\\r\n]|\\.)*")
_BRACES: Final = re.compile(r"\{(?:[^{}]|\{[^{}]*\})*\}")

_ENV_NAME = r"(?:[A-Z]+(?:_[A-Z]+)*(?:_\d{1,2})?|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_[A-Z]+)"
_CREDENTIAL_LABEL = (
    r"(?i:password|passwd|passphrase|secret|token|(?:api[-_ ]?)?key|비밀번호|암호|키|값|토큰|코드)"
)
_PLACEHOLDER: Final = re.compile(
    rf"\$\{{[^{{}}\"']*\}}|\$\{{\{{[^{{}}\"']*\}}\}}|=?\{{\{{[^{{}}\"']*\}}\}}|\$\([^()]*\)"
    rf"|\${_ENV_NAME}|%[A-Z]+(?:_[A-Z]+)*%|%s|%\([A-Za-z_]+\)s|\?"
    rf"|[<\[{{](?=[^<>\[\]{{}}]*{_CREDENTIAL_LABEL})[A-Za-z_\- 가-힣]*[>\]}}]"
    r"|<[A-Za-z가-힣]+(?: [A-Za-z가-힣]+)+>|(?i:change|replace)[-_]?(?i:me)(?:[-_][A-Za-z]+)*"
    r"|(?:[a-z]{2,5}[-_]){0,2}(?:\*{3,}|•{3,}|\.{3,}|…+)[A-Za-z\d]{1,4}(?![\w-])"
    r"|(?:sk(?:-proj|-ant(?:-api\d\d)?)?|xox[a-z]|xapp|ghp|tvly(?:-dev)?)[-_]"
    r"(?:\.{3,}|…+|[xX*]{3,}|(?i:your)(?:[-_][A-Za-z]+)+)"
    r"|AIza(?:Sy\w?)?[-_]?(?:\.{3,}|…+|[xX*]{3,}|(?i:your)(?:[-_][A-Za-z]+)+)"
    rf"|(?i:your)(?:[-_ ][A-Za-z]+)*[-_ ]{_CREDENTIAL_LABEL}(?:[-_ ]here)?"
    rf"|(?i:my)(?:[-_][A-Za-z]+)*[-_]{_CREDENTIAL_LABEL}|여기에[ _][A-Za-z가-힣 _]+"
    r"|(?=[A-Z_]*(?:KEY|PASS|PWD|SECRET|TOKEN|CRED))[A-Z]+(?:_[A-Z]+)+"
    r"|\*(?=[a-z_-]*(?:pass|pwd|secret|key|token|cred))[a-z]+(?:[_-][a-z]+)+"
    r"|!(?:Ref|Sub|GetAtt|ImportValue|vault|env|ENV|secret|reference|include)(?=\s)(?:\s+[\w.:/-]+)?"
    r"|\.{3,}|…+|[xX]{3,}(?:[-_][xX]{3,})*"
    r"|\((?:\\{1,2}[SswWdD]|\.|\[[^\]\r\n]+\])[*+?]{1,2}\)"
)
_BOUND: Final = re.compile(r":[a-z]+(?:_[a-z]+)*")
_IN_SCHEMA = r"(?i:required|optional|true|false|n/a|tbd|todo)"
_STATUS: Final = re.compile(
    rf"(?:{_IN_SCHEMA}|(?i:deprecated|not (?:required|needed)|case[- ](?:in)?sensitive))"
    rf"(?:\s*(?:[(),.;]|{_HIDDEN}).*)?|(?i:see|refer to|ask)(?: [A-Za-z]+){{1,2}}\.?",
    re.DOTALL,
)
_SCHEMA: Final = re.compile(rf"\s*{_IN_SCHEMA}\s*(?:[(),.;]|\Z)")
_RULE: Final = re.compile(
    r"(?i:(?:(?:string|value|field|input|data)\s+)?(?:must|should|needs?|has|have)\b"
    r"|at\s+(?:least|most)\b|min(?:imum)?\b|max(?:imum)?\b|between\b|up\s+to\b"
    r"|(?:use\s+)?\d{1,3}(?:\s*[-~–]\s*\d{1,3}|\+)?\s+(?=[a-z])|\d{1,3}-(?=[a-z]))"
    r".*\b(?i:characters?|chars?|letters?|digits?|numbers?|symbols?|words?|long|length)\b.*",
    re.DOTALL,
)

_COUNT: Final = re.compile(
    r"(?<!\d)\d{1,3}(?:\s*[~\-–]\s*\d{1,3})?\s*(?:자리|글자|자|일|개월|회|년|주|개)[가-힣]*"
)
_PROSE_WORD: Final = re.compile(
    r"[(\[“‘]*(?:[A-Za-z]+(?:['’/-][A-Za-z]+)*[가-힣]*|[가-힣]+|\d{1,3}[가-힣]*)[)\]”’.,;:!?…~]*"
    r"|[-–—/&+>]"
)
_GRAMMAR: Final = re.compile(
    r"a|an|the|this|that|these|those|any|each|every|either|neither|no|none|some|all|both|one|two"
    r"|three|four|five|six|seven|eight|nine|ten|twelve|same|another|other|such|your|my|our|their"
    r"|its|his|her|it|they|you|we|he|she|who|whose|which|what|whatever|anything|something|nothing"
    r"|everything|anyone|someone|everyone|nobody|where|when|how|why|whether|if|unless|until|while"
    r"|once|because|since|although|though|in|on|at|by|for|from|with|without|within|of|off|to|into"
    r"|onto|under|over|above|below|between|among|through|during|before|after|about|against|per|via"
    r"|as|like|upon|is|are|was|were|be|been|being|has|have|had|do|does|did|can|cannot|could|may"
    r"|might|must|shall|should|will|would|need|needs|not|never|always|only|also|just|still|already"
    r"|usually|often|sometimes|currently|now|then|here|there|again|and|or|but|nor|so|than|too|very"
    r"|more|less|most|least"
)
_OPENING: Final = re.compile(
    r"please|see|check|choose|contact|reset|change|ask|keep|store|pass|send|get|make|create"
    r"|generate|rotate|copy|paste|leave|provide|add|remove|delete|log|sign|click|go|find|read"
    r"|write|save|hide|show|avoid|ensure|verify|confirm|refer|follow|update|replace|fill|use|try"
    r"|enter|type|set|put|optional|invalid|wrong|incorrect|empty|blank|missing|temporary|new|old"
    r"|current|default|expire|unique|strong|weak|longer|shorter|case|case-sensitive|minimum|maximum|chosen"
    r"|given|written|shown|hidden|known|kept|sent|made|found|taken|held|seen|lost|stolen|email"
    r"|username|user|login|account|logs|log|name|id|plaintext|text|hash|password|key|token|secret"
)
_BEFORE_VALUE: Final = re.compile(
    r"use|try|enter|type|set|put|is|was|be|just|now|still|only|also|always|already|currently|new"
    r"|old|current|default|temporary|password|key|token|secret"
)
_BENT: Final = re.compile(r"[a-z]{2,}(?:ed|ing|able|ible|[^s\W]s)|[a-z]+['’](?:t|s|re|ll|ve|d)")
_CLAUSE: Final = re.compile(
    r"must|should|can|cannot|could|may|might|will|would|needs?|has|have|are|it|them|your|our|the|an?"
    r"|this|that|these|those|any|all|each|every|no|not"
)
_NAMES_FIELD: Final = re.compile(
    r"(?i:(?:[a-z][a-z'’-]*\s+){1,4}(?:password|passphrase|secret|token|key)s?(?![\w-]))"
)
_REMARK: Final = re.compile(
    r"(?!(?:[가-힣]|(?:대소?|소|특수)?문자|특수기호|영문|숫자|\d{1,3}(?:[~-]\d{1,3})?자리?)[,.;!?~…]\s)\S{2,}(?<=[,.;!?~…])\s|\S+\s+\("
)
_ASIDE: Final = re.compile(r"[ \t]+(?:\(|\[비밀값\])")
_JOINS_KINDS: Final = re.compile(
    r"(?<=[문어글자호대소벳리)])[ \t]?[/·+&][ \t]?"
    r"(?=(?:영문|영어|한글|숫자|(?:대소?|소|특수)?문자|(?:특수)?기호))"
    r"|(?<=[자호])[ \t]?\([^\w()\r\n]{1,40}(?:등[ \t]?)?\)"
)
_TONE: Final = re.compile(r"(?<=[가-힣.!?~])[ㅋㅎㅠㅜ]+")
_TELLS_VALUE: Final = re.compile(
    r"(?:\b(?:to|is|was|as|be|called|it['’]s)\s+|[,:;(–—]\s*)([a-z'’-]+)[.!)]*\Z"
    r"|\b(?:(?:re)?set|changed?|updated?|switched?)\s+(?:it\s+)?to\s+([a-z'’-]+)"
)

_KOREAN_WORDS: Final = (
    re.compile(r"[\"'“”‘’(\[]*(?:\d{1,3})?[가-힣]+[\"'“”‘’)\].,?!~…:·]*"),
    re.compile(r"[A-Z][A-Za-z]*[가-힣]*[)\].,]*|[-–—/>]"),
)
_TERM: Final = re.compile(
    r"(?<![\w-])(?i:sha-?\d{1,3}|md5|base64|utf-?8|oauth2?|argon2(?:id?)?|v\d{1,2}|k8s|s3|ec2|x509"
    r"|1password|http2|ipv[46]|i18n|pbkdf2(?:with)?(?:[-_]?hmac)?(?:[-_]?sha-?\d{1,3})?"
    r"|b64(?:en|de)code)(?![\w-])(?=[^A-Za-z\d]|\Z)"
    r"|(?<![\w-])(?i:sha-?\d{1,3}|v\d{1,2}|k8s|s3|ec2|oauth2|base64)(?=[가-힣])"
)
_PARTICLE: Final = re.compile(
    r"[가-힣]+(?:에서|에게|에|으로|로|을|를|은|는|이|가|와|과|도|만|마다|부터|까지|면|서|고|때)[.,]*"
)
_OBJECT_NOUN: Final = re.compile(r"[가-힣]{2}[을를]\s")
_NOUN: Final = re.compile(r"[가-힣]+(?:에서|에게|에|의|으로|로|을|를|은|는|이|가|와|과)[.,]*")
_VERB_STEM = "하되니" + "".join(chr(0xAC00 + at) for at in range(11_172) if at % 28 in (4, 18, 20))
_PREDICATE: Final = re.compile(
    rf"[가-힣]*(?:[{_VERB_STEM}이]다|죠|까|함|됨|음|기|[아어여해돼세네려겨켜와워봐줘져쳐둬나까지군데래게]요|[는은인]가)[)\].,?!~…]*"
)
_PLACE: Final = re.compile(r"\A[A-Za-z][A-Za-z.\- >/]*(?=에서\s)")
_COPULA = r"(?:입니다|이?에요|예요|이야|이다|임)"
_VALUE_FIRST: Final = re.compile(
    rf"\S+?(?:{_COPULA}|이고|이며|인데)[.,!~…]*(?:\s|\Z)"
    rf"|.*\s(?:{_COPULA}|야|이고|이며|인데|인가요|이?라고|으?로)(?:[\s.,!?~…]|\Z)"
)
_NOTE_END: Final = re.compile(
    r"[\n`→]|['’](?=[가-힣])|[ \t]\|(?=\s|\Z)|[\"'](?=\s*(?:[,}\]):]|\Z))"
)
_NOTE_WORD: Final = re.compile(
    r"[\"'“”‘’(\[]*(?:(?:변경|재설정|초기화|확인|참[고조]|문의|동일|별도|필수|선택|생략"
    r"|발급|입력|공유|요청|불?일치|누락|오류|만료)"
    r"(?:함|됨|중|완료|필요|예정|요망|불가|가능|하세요|바랍니다|했습니다|합니다|됩니다|했어요|해요)?"
    r"|없음|없어요|없습니다|있음|있습니다|비공개|미정|미설정|개수)[\"'“”‘’)\].,!~…]*"
    r"|(?:뭐|무엇|어떻게|왜|어디|언제|누구|몇|얼마|잊|기억|모르|아시|바꾸|변경|있|없|되|필요)"
    r"\S*[?？][\"'”’)\]]*"
)
_NOTE_TERMS = (
    r"변경|바꾸|재설정|초기화|설정|확인|참[고조]|문의|규정|정책|규칙|기준|등록|방법|사용자|관리자|담당자?"
    r"|안내|비밀번호|패스워드|암호|영문|숫자|문자|대문자|소문자|대소문자|특수문자|특수기호|필수|선택"
    r"|비공개|미정|동일|별도|생략|발급|입력|공유|요청|필요|저장|발송|전송|링크|개수|유효|만료|기간"
    r"|분실|유출|노출|암호화|해시|검증|검사|길이|복잡도|갱신|폐기|교체|표시|숨김|이상|이하|이내|조합"
    r"|포함|권장|금지|허용|제한|지원|처리|관리|보관|제공|적용|추가|삭제|생성|조회|기록|항목|형식|로그인"
    r"|최소|최대|매월|매년|분기|임시|초기|현재|이전|사내|회사|계정|시스템|이메일|생년월일|사번|전화번호"
    rf"|{_STATES}"
)
_RULE_WORD: Final = re.compile(
    rf"{_NOTE_TERMS}|(?i:\b(?:required|blank|empty|invalid|incorrect)\b)"
)
_NOTE: Final = re.compile(
    rf"(?>(?:[+&/]\s+)?[\"'“”‘’(\[]*"
    rf"(?:(?:{_NOTE_TERMS})+|[가-힣]{{2,4}}별(?=[ \t]+\S|로[ \t]+(?:다름|상이))"
    rf"|(?:SSO|LDAP|OTP|MFA)(?: 사용)?|(?i:{_TYPE_NAME}))"
    r"(?:은|는|이|가|을|를|과|와|로|으로|에|의|도|만|마다|별로|이나|나|시|\s?(?:중|후|전)|함|됨|임|입니다)?"
    r"[\"'“”‘’)\].,:·/]*(?:\s+|\Z))+"
)
_GIVES_VALUE: Final = re.compile(
    r"(?<![A-Za-z\d가-힣])([A-Za-z\d가-힣]+?)\s?(?:으로|로)"
    r"\s*(?:설정|변경|바꿔|바꿨|바꾸|지정|등록|입력|사용|해(?!시|석|제|독)|하|했|할|부탁)"
    r"|(?:비밀번호|패스워드|암호|비번|키|값|것|건|거|지금|현재|오늘|이번|임시)[은는]?\s+([가-힣]+?)(?:입니다|이에요|예요|이야|이다)[.!~…]*\Z"
    r"|(?:비밀번호|패스워드|암호|비번|키|값|것|건|거|지금|현재)[은는]\s+([가-힣]+?)[.!~…]*\Z"
    r"|(?<![A-Za-z가-힣])([A-Za-z가-힣]+?)이?라고(?=\s)"
    r"|맞(?:나요|죠|지|아요|습니까)"
)
_FORBIDS: Final = re.compile(r"지\s*(?:마|말|않)|안\s*(?:됩|돼|되)|금지")
_MANNER: Final = re.compile(
    r"새|따|별도|임의|자동|수시|강제|이상|이하|이내|숫자|문자|영문|대문자|소문자|대소문자|특수문자|조합"
    r"|개수|자리|글자|아래|다음|무작위|랜덤|\S+적|값|기본값|초기값|계정|아이디|이메일|메일"
    r"|사번|학번|생일|생년월일|전화번호|Term|\S+됩니다|\S+됨"
)

_PUBLIC_WORD = r"(?:[A-Z]{1,12}|[a-z]{1,12}|[A-Z][a-z]{1,11})"
_PUBLIC_CODE: Final = re.compile(
    rf"\d{{1,13}}|[A-Z0-9]{{1,9}}|[A-Z]{{2}}[A-Z0-9]{{9}}\d"
    rf"|{_PUBLIC_WORD}(?:[-_]{_PUBLIC_WORD}){{0,5}}"
)

_SORT_KEY: Final = re.compile(r"[a-z]{2,12}(?:[-_][a-z]{2,12}){0,2}")
_DEVICE_CODE: Final = re.compile(r"[B-DF-HJ-NP-TV-XZ]{4}-[B-DF-HJ-NP-TV-XZ]{4}")
_SIGN_IN: Final = re.compile(
    r"auth(?!ors?(?![a-z]))|callback|verif|confirm|(?<!p)reset|activat|log[-_]?in"
    r"|(?<![a-z])sign[-_]?(?:in|up)|[?&#]state=|invit|regist(?:er|ration)|recover|passw|unlock"
    r"|(?<![a-z])(?:otp|2fa|mfa|sso|join|pair)(?![a-z])|인증|확인"
)
_SAMPLE_LOGIN: Final = re.compile(r"(?i:user(?:name)?:p(?:ass(?:word|wd)?|wd?))")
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
    rf"{_NAME}(?:\s*(?=\.[A-Za-z_]+\(){_STEP}{_NAME}|{_STEP}{_NAME}|\[(?:[^\[\]\"']|{_QUOTED})*\]"
    rf"|\((?:[^()\"']|{_QUOTED}|\((?:[^()\"']|{_QUOTED})*\))*\))*"
)
_BREAK: Final = re.compile(r"[\r\n\"'()\[\]{},;`]")
_CHAINED: Final = re.compile(r"\s*\.[A-Za-z_]+\(")
_INPUT_VALUE: Final = re.compile(r"(?:e|evt|event)\.(?:target|currentTarget)\.value")
_ARGUMENT_LINE: Final = re.compile(
    r"(?:[ \t]+(?:or|and|if|else|\|\||\?\?)[ \t]+[A-Za-z_][\w.]*)*"
    r"[ \t]*+(?:,|(?:#[^\r\n]*)?(?:\r?\n|\Z))"
)
_ARGUMENTS: Final = re.compile(r"\s*(?:[A-Za-z_]\w*(?:\s*[=:]\s*[^,\n]*|(?:\.\w+)*),[ \t]*)*")
_CHOICE: Final = re.compile(r"\?\s*[\"']?\Z")
_CHOSEN: Final = re.compile(r"[A-Za-z_: -]+")
_PREFIX: Final = re.compile(r"[bfruBFRU]{1,2}(?=[\"'])")
_NESTED: Final = re.compile(r"\((?:[^()]|\([^()]*\))*\)|\[[^\[\]]*\]")


def _around(match: re.Match[str]) -> tuple[str, str]:
    """What stands before and after a match in the address that holds it."""
    text, (start, end) = match.string, match.span()
    before = _ADDRESS_EDGE.split(text[max(0, start - _LONGEST_NOTE) : start])[-1]
    return before, _ADDRESS_EDGE.split(text[end : end + _LONGEST_NOTE], maxsplit=1)[0]


def _public_code(match: re.Match[str]) -> bool:
    """``?code=005930`` names a stock, but ``/verify?code=482913`` signs somebody in."""
    name, _, value = match[0].partition("=")
    value = re.split(r"[#\"'`<]|[^\x21-\x7e]", value, maxsplit=1)[0].rstrip(".,;:)]}>!?")
    if name[1:].lower() == "key":
        return _SORT_KEY.fullmatch(value) is not None and not _names_credential(value)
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
        given = found.partition("=")[2]
        start = match.end() - len(given)
        value = re.split(r"[\"'`]|[^\x21-\x7e]", given, maxsplit=1)[0].rstrip(",;:)]!")
        return (
            given > "\x7f"
            or _public_code(match)
            or any(_PLACEHOLDER.fullmatch(text) for text in (value, value.rstrip(".")))
            or (given[:1] == "<" and _PLACEHOLDER.match(match.string, start) is not None)
        )
    if found.endswith("@"):
        login = found[:-1].partition("://")[2]
        password = login.partition(":")[2]
        return any((_SAMPLE_LOGIN.fullmatch(login), _PLACEHOLDER.fullmatch(password)))
    if _PLACEHOLDER.fullmatch(found):
        return True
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


def _states_value(note: str) -> bool:
    """``무지개로 설정해 주세요`` hands over a password in the middle of a sentence."""
    if _FORBIDS.search(note):
        return False
    stated = [next(filter(None, match.groups()), "") for match in _GIVES_VALUE.finditer(note)]
    return not all(_MANNER.fullmatch(word) or _NOTE_WORD.fullmatch(word) for word in stated)


def _english_sentence(words: list[str]) -> bool:
    plain = [re.sub(r"[^a-z'’/-]", "", word.lower()) for word in words]

    def known(word: str) -> bool:
        return any(words.fullmatch(word) for words in (_GRAMMAR, _OPENING, _BENT))

    told = [match[1] or match[2] for match in _TELLS_VALUE.finditer(" ".join(words).lower())]
    clause = _CLAUSE.fullmatch(plain[1]) is not None
    return (
        (known(plain[0]) or (clause and len(plain) > 3))
        and (known(plain[1]) or not _BEFORE_VALUE.fullmatch(plain[0]))
        and any(_GRAMMAR.fullmatch(word) for word in plain[1:])
        and all(known(word) for word in told)
    )


def _korean_sentence(words: list[str]) -> bool:
    note = " ".join(words)
    if not all(any(kind.fullmatch(word) for kind in _KOREAN_WORDS) for word in words):
        return False
    linked = any(_PARTICLE.fullmatch(word) for word in words[:-1])
    ended = (
        _PREDICATE.fullmatch(words[-1])
        or (len(words) > 2 and note.endswith(("?", "？")))
        or _OBJECT_NOUN.search(note)
        or len(words) > 2
        or _NOTE.fullmatch(words[-1])
    )
    if not ended or _VALUE_FIRST.match(note) or _states_value(note):
        return False
    first = next(word for word in words if re.search(r"[가-힣]", word))
    named = re.match(r"(?!Term\b)[A-Za-z]", words[0])
    if named and first is not words[0] and not _NOUN.fullmatch(first):
        return False
    return linked or re.search(rf"{_COPULA}\W*\Z", note) is None


def _sentence(text: str) -> bool:
    """Whether unquoted words are a sentence about the field, all letters and small numbers.

    A password alone on its line, or one followed by a remark, is not.
    """
    text = _JOINS_KINDS.sub(" ", _TONE.sub("", text))
    known = _TERM.sub("Term", _COUNT.sub("개수", _PLACE.sub("화면", text)))
    words = re.sub(r"(?<=[가-힣])\(", " (", known).split()
    if _REMARK.match(text) or not all(_PROSE_WORD.fullmatch(word) for word in words):
        return False
    if _NAMES_FIELD.match(" ".join(words)):
        return True
    english = next((at for at, word in enumerate(words) if re.search(r"[가-힣]", word)), len(words))
    if english > 2:
        return _english_sentence(words[:english])
    return english < len(words) > 1 and _korean_sentence(words)


def _korean_note(text: str) -> bool:
    """``영문과 숫자 조합`` lists what a password needs, and ``API 키`` names it once more."""
    note = _COUNT.sub("개수", _JOINS_KINDS.sub(" ", text))
    note = re.sub(r"(?<=[가-힣])\(", " (", note)
    named = not note.isascii() and _LABEL.fullmatch(note)
    return any((_NOTE_WORD.fullmatch(note), _NOTE.fullmatch(note), named))


def _status(text: str) -> bool:
    """``required``, ``case sensitive`` or ``see 1Password``."""
    said = _TERM.sub("Term", text)
    return _STATUS.fullmatch(said) is not None and _plain(said)


_LABEL: Final = re.compile(
    r"(?:(?:새|현재|기존|이전)\s*)?(?:비밀번호|패스워드|API 키)"
    r"(?:\s*(?:확인|변경|입력|재설정|찾기|표시|숨기기))?"
    r"|(?:(?:New|Current|Old|Confirm|Show|Hide|Enter|Forgot|Change|Reset|Your) )*"
    r"(?:Password|API [Kk]ey|(?<= )password)(?: (?:confirmation|again))?"
)


def _rule(text: str) -> bool:
    return _plain(text) and _RULE.fullmatch(text) is not None


def describes(value: str) -> bool:
    """Whether a quoted or stored value describes a credential instead of being one."""
    value = value.strip()
    if len(value) > _LONGEST_CALL:
        return False
    if not value or value in MASKED_VALUES or _PLACEHOLDER.fullmatch(value):
        return True
    if _korean_note(value) or _rule(value) or _LABEL.fullmatch(value):
        return True
    if (_names_credential(value) or _RULE_WORD.search(value)) and _sentence(value):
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
    while index < (limit := min(len(text), start + (_LONGEST_CALL if depth else _LONGEST_NOTE))):
        found = _BREAK.search(text, index, limit)
        if found is None:
            index = limit
            break
        index, char = found.start(), found[0]
        if char in "\r\n":
            line_end = line_end or index
            if not depth and not _CHAINED.match(text, index):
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
        elif not depth and (char in ",;" or index > start):
            break
        index += 1
    return text[start : line_end if depth and line_end else index]


def _code_literal(before: str, value: str) -> bool:
    looked_up = re.search(r"\d", value) is None and _names_credential(value)
    named = before.rstrip().endswith(("(", "[")) and (
        re.fullmatch(_ENV_NAME, value) is not None
        or re.fullmatch(r"[A-Za-z가-힣 _()'-]+[:?]\s*", value) is not None
        or looked_up
        or (_LOOKUP.search(before) is not None and re.fullmatch(r"[A-Za-z_.-]+", value) is not None)
    )
    if looked_up and (_SECTION.search(before) or _NAMED_ARGUMENT.search(before)):
        return True
    option = re.search(r"[(,]\s*([a-z_]+)\s*=\s*\Z", before)
    if option and re.fullmatch(r"[A-Za-z_]+", value) and not _HOLDS_VALUE.search(option[1]):
        return True
    return (
        named
        or describes(value)
        or re.fullmatch(r"[^\w\s]{1,2}|[A-Za-z]{1,3}", value) is not None
        or (re.search(r"[=!]==?\s*\Z", before) is not None and value.isalpha())
        or (value.startswith("^") and value.endswith("$"))
    )


def _hidden_literals(start: int, expression: str) -> list[Span]:
    return [
        (start + match.start(match.lastindex), start + match.end(match.lastindex))
        for match in _LITERAL.finditer(expression)
        if match.lastindex
        and not re.match(r"\s*:", expression[match.end() :])
        and not _code_literal(expression[: match.start()], match.group(match.lastindex))
    ]


def _refers(chain: str, key: str) -> bool:
    called = re.match(rf"({_NAME}(?:{_STEP}{_NAME})*)\(", chain)
    nested = re.search(rf"{_STEP}|\[", chain) is not None
    if _GENERIC.match(chain):
        return True
    if _CONFIG.match(chain):
        return nested or called is not None
    if called is not None:
        callee = called[1]
        known = re.search(_STEP, callee) or _FUNCTION.fullmatch(callee)
        return bool(key) or known is not None or _names_credential(callee) or ")." in chain
    if nested:
        known = bool(key) or _OBJECT.match(chain) is not None
        return known and (_names_credential(chain) or _INPUT_VALUE.fullmatch(chain) is not None)
    if not key:
        return False
    if _CREDENTIAL_WORD.fullmatch(chain) or _DERIVED.fullmatch(chain):
        return True
    word = re.fullmatch(r"[A-Za-z$]+", chain) and not re.search(r"[a-z][A-Z]", chain)
    same = re.sub(r"[\W_]", "", chain).lower() == re.sub(r"[\W_]", "", key).lower()
    quoted = re.search(r"[\"'][ \t]*[:=]", key) is not None
    return (_names_credential(chain) and (same or not word)) or (quoted and not word)


def _structure(expression: str) -> bool:
    skeleton = _LITERAL.sub("", expression)
    for part in re.split(r"[{}\[\],\n]", skeleton):
        _, colon, value = part.partition(":")
        value = value.strip()
        if colon and value and not (describes(value) or re.fullmatch(r"\d{1,3}", value)):
            return False
    return not _mixed(skeleton)


def _random(part: str) -> bool:
    """``Ux7qPm2v`` is no word or number, and nobody names a thing ``RldYaYDxJKYQUIH7``."""
    if not _WORD_OR_NUMBER.fullmatch(part):
        return _TERM.fullmatch(part) is None
    humps = _HUMP.findall(part) if len(part) > _LONGEST_NAME else []
    return len(humps) > 1 and any(
        _UNSPEAKABLE.fullmatch(hump) for hump in humps if not hump.isupper()
    )


def looks_secret(word: str, *, given: bool, new: bool = False) -> bool:
    """Whether a word apart from its label is the secret it announces: ``Harbor!2231`` is.

    Words and numbers joined the way names are, ``gpt-4o-mini`` or ``harbor2231``, are one only
    where ``given`` as the value, and ``PROJ-1234`` only as the ``new`` one. ``v3.12.4`` and
    ``min_length=12`` never are.
    """
    if not _KEY_SHAPE.fullmatch(word) or _ADDRESS.match(word) or _PLACEHOLDER.fullmatch(word):
        return False
    name = word.strip(_AROUND)
    if any(known.fullmatch(name) for known in (_TERM, _MEASURE, _RESOURCE)):
        return False
    if _SETTING_READ.match(name):
        return False
    setting, _, value = name.partition("=")
    if _names_credential(setting) and _KEY_SHAPE.fullmatch(value):
        return True
    if _RECORD_GIVEN.match(name) or _ADDRESS.match(value):
        return False
    if not given and any(known.fullmatch(name) for known in (_MODEL_NUMBER, _VERSIONED)):
        return False
    if any(_random(part) for part in _JOINT.split(name) if part):
        return _PATTERN.search(word) is None
    field = _names_credential(name) and len(re.findall(r"\d", name)) == 1
    if not given or field or _REFERENCE.fullmatch(name):
        return False
    return new or _NUMBERED.fullmatch(name) is None


def chosen_by_people(label: str) -> bool:
    """A password may be a name and a year. An API key never is."""
    return re.match(r"(?i:pass|비밀|패스)", label) is not None


def is_value(word: str, *, given: bool, new: bool = False) -> bool:
    """Whether a word is the secret. A number is one only where a person's password is ``given``."""
    number = given and _NUMBER_GIVEN.fullmatch(word.strip(_AROUND))
    return looks_secret(word, given=given, new=new) or bool(number)


def below_label(
    text: str,
    start: int,
    label: str,
    *,
    explained: bool | None = None,
    accounts: bool = False,
    form: bool = False,
) -> list[Span]:
    """The value on the line below a label that ends at ``start``, or the values listed there.

    Below a label that was ``explained``, a name and a number are one only after an arrow or such,
    and so they are in a list of ``accounts`` and in a ``form`` that goes on with other fields. A
    form may still give one for each use: ``- 운영: …``.
    None is for a label with nothing by it: it needs no explaining, unless it is left blank in a
    form that goes on with other fields. A line with a label of its own goes on for that one.
    """
    rows = _listed(text, start, label, explained=explained, accounts=accounts, form=form)
    return [value for row in rows for value in row.values]


class _Row(NamedTuple):
    """A line of the list below a label, from the end of the line above, and its table's head."""

    start: int
    end: int
    values: list[Span]
    head: Span | None


def _listed(
    text: str,
    start: int,
    label: str,
    *,
    explained: bool | None,
    accounts: bool = False,
    form: bool = False,
) -> Iterator[_Row]:
    """The lines of the list below a label, with the values that they hold.

    ``- 부산: 별도 문의`` has none, and the list goes on. So does one that the label pointed at,
    ``비밀번호: 아래 참조``, past any line, but for a blank one below a mere note. One below another
    explanation ends at the first line that is not about a value or another thing.

    The first row of a table can hold values too, but a word in capitals names a column there.
    """
    pointed = explained is False
    explained = _beside_items(text, start, start) if explained is None else explained
    valued, head, heads = False, None, list[str]()
    for _ in range(_MOST_ITEMS):
        line, table = _LINE_BELOW.match(text, start), _TABLE_HEAD.match(text, start)
        if line is None:
            return
        if table:
            head, end = table.span(), table.end()
            heads = _heads(table["heads"])
            found = _on_line_below(text, start, label, explained, accounts, True, pointed, ())
            found = [span for span in found if not text[slice(*span)].isupper()]
        else:
            end = text.find("\n", line.end())
            end = end if end >= 0 else len(text)
            if head and not _ROW_BELOW.match(text, start):
                head, heads = None, []
            found = _on_line_below(text, start, label, explained, accounts, form, pointed, heads)
            if not (found or _in_list(text, start, explained, pointed)):
                return
        yield _Row(start, end, found, head)
        if end == len(text) or _has_a_label(text, start, end, label, pointed):
            return
        valued = valued or bool(found) or _MASKED_BELOW.match(text, start) is not None
        adjoins = _NEXT_LINE.match(text, end) is not None
        more = pointed and (adjoins or _HEADS_MORE.match(text, end))
        if not (more or _NEXT_ITEM.match(text, end)):
            return
        if not (adjoins or valued or _is_item(text, start)):
            return
        start = end


def _has_a_label(text: str, start: int, end: int, label: str, pointed: bool) -> bool:
    """Whether a line of a list has a label of its own, which the rest of the list is for.

    ``- AWS_SECRET_ACCESS_KEY: …`` is only one more item in a list of passwords. It is without a
    mark too, where the label ``pointed`` below and the next line has none either.
    """
    marked = _ANY_ITEM.match(text, start) is not None
    item = not _SETTING.search(label)
    item = item and (marked or (pointed and _ITEM_BELOW.match(text, end) is None))
    names = _NEXT_LABEL.finditer(text, start, end)
    return any(not (item and _SETTING.match(name[0])) for name in names)


def _heads(line: str) -> list[str]:
    """The names of the columns of a table, with "" for those that hold the values.

    Next to ``관리자`` or ``관리자 비밀번호``, ``사용자`` is another one that a password is for.
    Next to ``비밀번호`` it is the name of a person.
    """
    cells = line.rstrip().removesuffix("|").split("|")
    names = [cell.strip()[-_LONGEST_HEAD:] or "-" for cell in cells]
    holding = [name for name in names if _LEADS_TO_VALUE.search(f"{name}:")]
    paired = holding or [name for name in names if _ADMINS.fullmatch(name)]
    if paired and all(_ADMINS.match(name) for name in paired):
        kinds = (_ADMINS, _USERS)
        names = ["-" if any(kind.fullmatch(name) for kind in kinds) else name for name in names]
    return ["" if name in holding else name for name in names]


def _is_item(text: str, start: int) -> bool:
    """Whether the line below ``start`` is one of a list, or its heading, and not a mere note."""
    kinds = (_ANY_ITEM, _NAMED_BELOW, _HEADS_MORE)
    return any(kind.match(text, start) for kind in kinds)


def _in_list(text: str, start: int, explained: bool, pointed: bool) -> bool:
    """Whether the line below ``start`` belongs to a list of values without holding one."""
    if _MASKED_BELOW.match(text, start) or other_item(text, start):
        return True
    if not pointed:
        return not explained and _ANY_ITEM.match(text, start) is not None
    heading = _HEADS_MORE.match(text, start)
    return heading is None or not _another(heading["heading"])


def open_list(text: str, start: int, label: str) -> list[Span] | None:
    """The lines to read the rest of the list below a label with, if more may follow ``text``.

    They are the rest of the line of the label, the first line below it, the first that holds a
    value and the head of the table that ``text`` ends in.
    """
    end = text.find("\n", start, start + _LONGEST_NOTE)
    if end < 0:
        return None
    last = text.rfind("\n")
    if not text[end:last].strip():
        return [(start, end)]
    blank = _NOTHING.fullmatch(text[start:end].rstrip()) is not None
    headed = (None, False, False) if blank else _headed(text, start, label)
    if headed is None:
        return None
    explained, accounts, form = headed
    rows = [*_listed(text, end, label, explained=explained, accounts=accounts, form=form)]
    rest = text[rows[-1].end : last] if rows else text
    if not rows or (rest.strip() and _MAY_HEAD_MORE.fullmatch(rest) is None):
        return None
    held = [row for row in rows if row.values or _MASKED_BELOW.match(text, row.start)]
    kept = {(row.start, row.end) for row in (rows[0], *held[:1])}
    if rows[-1].head:
        kept.add(rows[-1].head)
    return [(start, end), *sorted(kept)]


def _beside_items(text: str, start: int, end: int) -> bool:
    """Whether a label that ends at ``start`` is an item, like the next one: ``- 시리얼: …``.

    The next one is below ``end``, where the line of the label ends.
    """
    line = text.rfind("\n", max(0, start - _LONGEST_NOTE), start) + 1
    own, below = _OWN_ITEM.match(text, line, start), _ITEM_BELOW.match(text, end)
    return own is not None and below is not None and len(below[1]) <= len(own[1])


def other_item(line: str, start: int = 0) -> re.Match[str] | None:
    """``- 계정: ops_admin`` in a list of passwords names another thing, and the list goes on."""
    below = _LINE_BELOW.match(line, start)
    item = _ITEM.match(line, below.end() if below else start)
    if item is None or not (_OTHER_THING.search(item[0]) or _KNOWN_BY_CODE.search(item[0])):
        return None
    return item


def _on_line_below(
    text: str,
    start: int,
    label: str,
    explained: bool,
    accounts: bool,
    form: bool,
    pointed: bool,
    heads: Sequence[str],
) -> list[Span]:
    line = _LINE_BELOW.match(text, start)
    if line is None or _PROMPT.match(text, line.end()):
        return []
    alone = _ON_ITS_OWN_LINE.match(text, start)
    if alone and not _names_another(text, alone, explained):
        given = not (explained or accounts or form or alone["item"])
        if is_value(alone["value"], given=given and chosen_by_people(label)):
            return [_value_in(alone, alone.end("value"), "value")]
    return _keys_on_line(
        text,
        line.end(),
        label,
        below=True,
        explained=explained,
        accounts=accounts,
        form=form,
        pointed=pointed,
        heads=heads,
    )


def _names_another(text: str, line: re.Match[str], explained: bool) -> bool:
    """Whether ``- 시리얼: …``, a line that ends with one word, is not about the label above."""
    item = line["item"]
    if not item:
        return False
    return explained or other_item(text, line.start()) is not None or _is_code(line["value"], item)


def _value_in(found: re.Match[str], end: int, group: int | str = 1) -> Span:
    """``DB_PASSWORD=…`` names its own value: the name stays, and only the value is hidden."""
    word, start = found[group], found.start(group)
    named = _NAMES_ITS_VALUE.match(word)
    if named and _names_credential(named[0]) and _KEY_SHAPE.fullmatch(word, named.end()):
        start += named.end()
    return start, end


def _end_of_line(text: str, start: int) -> int:
    """Where the line that ``start`` is on ends, or how far a long one is read."""
    end = text.find("\n", start, start + _LONGEST_NOTE)
    return min(len(text), start + _LONGEST_NOTE) if end < 0 else end


def _keys_on_rest(text: str, start: int) -> list[Span]:
    """Any other word shaped like a key on the line of a value may be another one."""
    stop = _end_of_line(text, start)
    words = [word for word in _words(text, start, stop) if _KEY_SHAPE.fullmatch(word[1])]
    return [_value_in(word, word.end()) for word in words]


def _below_line(
    text: str, start: int, label: str, *, valued: bool = False, shown: int | None = None
) -> list[Span]:
    """The values below the line of a label. One that has its own value may still head a list.

    A value that ends where ``shown`` starts says nothing of that list. It is read hidden, as the
    next check reads it. Below ``변경 대상 계정 목록`` a name and a number are an account, whatever
    the label asks for. The first few labels of a line read that list for the rest.
    """
    headed = _headed(text, start, label, valued=valued, shown=shown)
    if headed is None:
        return []
    explained, accounts, form = headed
    end = text.index("\n", start)
    return below_label(text, end, label, explained=explained, accounts=accounts, form=form)


def _headed(
    text: str, start: int, label: str, *, valued: bool = False, shown: int | None = None
) -> tuple[bool, bool, bool] | None:
    """Whether a label is explained on its line, heads a list of accounts and stands in a form.

    None when that line heads no list. Below ``비밀번호: 바꿨습니다`` or ``분기마다 변경``
    only random values are passwords for sure, which is what a list of accounts is read for too.
    A table is one of passwords where a column is named for them: ``| 항목 | 값 |`` holds any
    setting.
    """
    end = text.find("\n", start, start + _LONGEST_NOTE)
    line = text[max(0, start - _LONGEST_NOTE) : max(end, 0)].rpartition("\n")[2].rstrip("\r")
    valued = valued or any(mask in line for mask in MASKED_VALUES)
    fence = _FENCE_BELOW.match(text, end) if end >= 0 else None
    if end < 0 or (valued and not _NEXT_ITEM.match(text, fence.end() if fence else end)):
        return None
    before = text[max(0, start - _LONGEST_NOTE) : start].rpartition("\n")[2]
    kinds = [chosen_by_people(name[0]) for name in _NEXT_LABEL.finditer(before)]
    if kinds.count(chosen_by_people(label)) > _MOST_LABELS:
        return None
    if shown is not None:
        line = f"{''.join(before.rpartition(label)[:2])}: [비밀값]{text[shown:end].rstrip()}"
    leads_below = _POINTS_BELOW.search(line) or _RENEWED.search(line)
    if not leads_below and (table := _TABLE_HEAD.match(text, end)):
        named = _HOLDS_PASSWORDS.search(table["heads"]) is not None
        leads_below = named if chosen_by_people(label) else "" in _heads(table["heads"])
    hidden = valued or shown is not None
    by_use = _LISTED_BY_USE.match(text, end) is not None
    if not (hidden or _MAY_LIST_BY_USE.search(line)):
        by_use = by_use and _STATES_RULE.search(line) and not _ACCOUNT_BY_USE.match(text, end)
    listed, note = leads_below or by_use, line.rpartition(label)[2]
    apart = not (listed or hidden or _beside_items(text, start, end))
    if apart and _NEWLY_GIVEN.search(note) and _lists_random(text, end, label):
        return False, True, False
    return not listed, _LISTS_NAMES.search(note) is not None, _in_form(text, start, end)


def _lists_random(text: str, start: int, label: str) -> bool:
    """Whether the list below a line like ``비밀번호: 바꿨습니다`` starts with a random value.

    One that is hidden there anyway counts too, as the next check reads it hidden. An example is
    no password, nor is what ``- 문서: …`` or ``- 배포: …`` is known by.
    """
    line = _LINE_BELOW.match(text, start)
    if line is None:
        return False
    at, stop = line.end(), _end_of_line(text, line.end())
    spans = [word.span(1) for word in _words(text, at, stop) if _generated(word[1])]
    spans += [masked.span() for masked in _MASKED.finditer(text, at, stop)]
    spans += _on_line_below(text, start, label, True, False, False, False, ())
    if not spans or _EXAMPLE.search(text, at, min(spans)[0]):
        return False
    owner = _item_name(text, at, *min(spans), pointed=False, heads=())
    return owner is not None and not (_another(owner) or _NAMES_RECORD.search(owner))


def _generated(word: str) -> bool:
    """Whether a random word is more likely a password than the name of something.

    ``NT950XED``, ``job_01HZX3K9``, ``Argon2idHasher`` and ``\\\\nas01\\Team7`` are such names.
    """
    if "\\" in word or word in {word.lower(), word.upper()}:
        return False
    if _NUMBERED_ID.match(word) or _READABLE.search(word):
        return False
    return looks_secret(word, given=False)


def _in_form(text: str, start: int, end: int) -> bool:
    """Whether the line of a label is one of a form that goes on: ``주최: …`` below, as above it."""
    line = text.rfind("\n", 0, start) + 1
    above = text.rfind("\n", 0, max(0, line - 1)) + 1
    rows = [_FORM_LINE.match(text, at) for at in (above, line, end + 1)] if above < line else []
    shapes = {(row["indent"], bool(row["mark"])) if row else None for row in rows}
    return len(shapes) == 1 and None not in shapes


def in_open_quote(text: str, start: int, label: str) -> list[Span]:
    """The value of a label that ends at ``start`` in a quote that never closes."""
    return _keys_on_line(text, start, label) if _OPEN_QUOTE.match(text, start) else []


def _words(text: str, start: int, stop: int) -> Iterator[re.Match[str]]:
    """The words that begin before ``stop``, each as long as it is."""
    while word := _LATER_WORD.search(text, start, stop):
        if word.end() == stop:
            word = _LATER_WORD.match(text, word.start()) or word
        yield word
        start = word.end()


def _of_other_labels(text: str, start: int, stop: int) -> list[Span]:
    """What belongs to other labels: the rest of a line, or of the brackets that hold one."""
    spans: list[Span] = []
    while label := _NEXT_LABEL.search(text, start, stop):
        opened = text.count("(", start, label.start()) - text.count(")", start, label.start())
        closed = text.find(")", label.end(), stop) if opened > 0 else -1
        spans.append((label.start(), start := closed if closed >= 0 else stop))
    return spans


def _item_name(
    text: str, start: int, at: int, end: int, *, pointed: bool, heads: Sequence[str]
) -> str | None:
    """The name of the item that a word on the line of a list belongs to, "" where it has none.

    All that stands before the word is the name in ``- 본사: …``, ``- 본사 3층 …`` and
    ``| 본사 | 운영 | …``. A line without a mark is an item only where the label ``pointed`` at it.
    The head of a table tells which column holds the values, or that one is about another thing.
    """
    lead = text[start:at] + ("(" if text.startswith("(", at) else "")
    row = _IN_ROW.fullmatch(lead) if "|" in lead else None
    if row and heads:
        head = _column(lead, heads)
        if "" in heads:
            return None if head else ""
        if _another(head) or _COUNTED.search(head) or _HAS_A_CODE.search(head):
            return head
    if row and row["cell"]:
        return row["cell"].strip()
    if row:
        return "" if _ONLY_CELL.match(text, end) else None
    item = _ITEM_LEAD.fullmatch(lead)
    if item is None or not (item["mark"] or (pointed and item["apart"] in (":", "="))):
        return None
    return item["name"] if item["apart"] or _ENDS_LINE.match(text, end) else None


def _column(lead: str, heads: Sequence[str]) -> str:
    """The head of the column that follows ``lead`` in a row of a table."""
    return heads[min(lead.lstrip().removeprefix("|").count("|"), len(heads) - 1)]


def _beside_the_value(lead: str, word: str, heads: Sequence[str]) -> bool:
    """Whether the head of a table tells that ``word`` is in a column of something else.

    Not in ``| 초기값 | … | … |``, a row of values, nor after another word: ``| ops_admin / … |``.
    A word like a key is another thing only in a column of codes, ``시리얼``, or where it may be
    an account, ``h2024015``, that the column of values is for.
    """
    if not heads or "|" not in lead:
        return False
    head, word = _column(lead, heads), word.strip(_AROUND)
    if _is_code(word, head):
        return True
    alone = _IN_ROW.fullmatch(lead) is not None
    if "" not in heads:
        first = lead.lstrip().removeprefix("|").partition("|")[0].strip()
        if _LEADS_TO_VALUE.search(f"{first}:") or not alone:
            return False
    if looks_secret(word, given=False):
        account = "" in heads and alone and _ACCOUNT.fullmatch(word)
        kinds = (_KNOWN_BY_CODE, *([_NAMES_ACCOUNT] if account else []))
        return any(kind.search(f"{head}:") for kind in kinds)
    return _another(head)


def _is_code(word: str, name: str) -> bool:
    """``- 교육 과정: SEC101`` and ``- 제품: NT950XED`` give a code, in capitals and digits."""
    return _CODE.fullmatch(word) is not None and _HAS_A_CODE.search(name) is not None


def _is_count(word: str, name: str) -> bool:
    """``- 급여: 3500000`` gives an amount and ``- 방문객: 1204`` how many came.

    ``- 방문객: 71930482`` is the password of their Wi-Fi, which takes eight digits.
    """
    if _COUNT_OR_CALL.fullmatch(word):
        return True
    of_wifi = len(word) > 7 and name.rstrip().endswith("방문객")
    return word.isdigit() and not of_wifi and _COUNTED.search(name) is not None


def _another(name: str, *, chosen: bool = True) -> bool:
    """Whether ``- 서버: …`` or ``[담당자]`` is about something else than the value of a label.

    ``- DB 서버: …`` names the place that the value is for. ``- 방문자: …`` and ``- 대상 서버: …``
    do too, but a name and a number that a person may have ``chosen`` can be an account or a
    server there.
    """
    if _NAMES_PLACE.fullmatch(name):
        return chosen and _NAMES_NO_PLACE.match(name) is not None
    kinds = (_OTHER_THING, _KNOWN_BY_CODE, *([_OF_ANOTHER, _OF_ONE_WORD] if chosen else []))
    return any(kind.search(f"{name}:") for kind in kinds)


def _keys_on_line(
    text: str,
    start: int,
    label: str,
    *,
    flagged: bool = False,
    below: bool = False,
    explained: bool = False,
    accounts: bool = False,
    form: bool = False,
    pointed: bool = False,
    heads: Sequence[str] = (),
    stated: bool = False,
) -> list[Span]:
    """``비밀번호: 아래와 같이 변경 → …`` explains first and gives the value later on.

    Once the text by the label or one of the words is ``flagged``, any other word shaped like a
    key may be the value. The line of a label may go on about another thing, ``담당: kim2024``,
    and so may the one ``below`` it. A word there is the value where it starts the line or is told
    to be, or if nothing is named so.
    """

    def announced(word: re.Match[str]) -> bool:
        at, end = word.span(1)
        set_to = _SET_TO.match(word[1])
        value = word[1][set_to.end() :] if set_to else word[1]
        if set_to and (_names_credential(set_to[1]) or not is_value(value, given=True, new=True)):
            set_to, value = None, word[1]
        at = end - len(value)
        end -= text[end - 1] == "("
        name = value.strip(_AROUND)
        near = max(0, at - _LONGEST_LEAD)
        lead = text[max(start, near) : at]
        beside = "" in heads and "|" in lead and _column(lead, heads) != ""
        handed = _HANDED_OVER.match(text, end) is not None
        renewed = not beside and _RENEWED.search(text, near, at) is not None
        spelled = handed and re.fullmatch(r"[A-Za-z]{8,}", name) is not None
        if not spelled and not is_value(value, given=True, new=True):
            return False
        if below and _EXAMPLE.search(lead):
            return False
        coded = _LEADS_TO_RECORD.search(lead) or _KNOWN_BY_CODE.search(text, near, at)
        if coded and not _HAS_SYMBOL.search(name):
            return False
        starts = _AT_START.fullmatch(lead) is not None
        by_use = _NAMES_USE.search(lead) is not None
        told = renewed or _LEADS_TO_VALUE.search(lead) is not None
        told = told or (by_use and not (below and (explained or accounts)))
        placed = starts and not explained
        if below:
            owner = _item_name(text, start, at, end, pointed=pointed, heads=heads)
            if _is_code(name, owner or ""):
                return False
            item = not explained and owner is not None and not _another(owner, chosen=False)
            placed = placed or (
                item and not (_is_count(name, owner or "") or _another(owner or ""))
            )
            setting = "=" in name and _names_credential(name.partition("=")[0])
            if not (told or by_use or starts or item or setting or _UNLIKE_A_NAME.search(name)):
                return False
        else:
            apart = not explained and lead.rstrip().endswith(_SETS_APART)
            for_use = set_to is not None and _FOR_USE.fullmatch(set_to[1])
            apart = apart and (for_use or _NAMED.search(text, near, at) is None)
            kinds = (_OF_ANOTHER, *([_OF_ONE_WORD] if _CODE.fullmatch(name) else []))
            another = any(kind.search(text, near, at) for kind in kinds)
            told = told or ((stated or apart) and not another)
        last = handed or ((renewed or stated) and _KNOWN_BY_NUMBER.match(text, at) is None)
        named = not (renewed or stated or (below and (told or starts)))
        named = named and _VERSIONED.fullmatch(name) is not None
        named = named or _LEADS_TO_NUMBER.search(lead) is not None
        about = named or _ABOUT_ITS_FORM.search(text, near, at) is not None
        chosen = chosen_by_people(label) or (stated and name.isalnum())
        placed = placed and not (accounts or form)
        given = chosen and (told or placed) and last and not about
        new = given and renewed and handed
        return (new and spelled) or is_value(value, given=given, new=new)

    stop = _end_of_line(text, start)
    words = list(_words(text, start, stop))
    others = _of_other_labels(text, start, stop)
    own = [w for w in words if not any(a <= w.start() < b for a, b in others)]
    found = [_value_in(word, word.end()) for word in own if announced(word)]
    if found or flagged:
        named = _ITEM.match(text, start) if below else None
        rest = [word for word in words if not named or word.end() > named.end()]
        keys = [
            _value_in(word, word.end())
            for word in rest
            if _KEY_SHAPE.fullmatch(word[1])
            and not _beside_the_value(text[start : word.start(1)], word[1], heads)
        ]
        found = [*dict.fromkeys((*found, *keys))]
    if below:
        return found
    shown = start if flagged else None
    return [*found, *_below_line(text, start, label, valued=bool(found), shown=shown)]


def _spans_at(text: str, start: int, label: str, *, code: bool) -> list[Span] | None:
    """Secret literals inside an ordinary expression, or None when the value itself is one.

    In ``code`` a bare name reads as a variable: ``connect(password=password)``. What only heads
    the list below, ``비밀번호: 지점별``, is no value itself.
    """
    heading = _HEADS_LIST.match(text, start)
    if heading and heading["unlisted"]:
        past = heading.end()
        heading = None if other_item(text, past) or _beside_items(text, past, past) else heading
    if heading:
        return _keys_on_line(text, heading.end(), label)
    prefix = _PREFIX.match(text, start)
    start = prefix.end() if prefix else start
    literal = _LITERAL.match(text, start)
    if literal and literal.lastindex:
        inner = literal.group(literal.lastindex)
        return [] if describes(inner) else [literal.span(literal.lastindex)]
    shown = _CODE_SPAN.match(text, start)
    if shown and (
        describes(shown[1]) or (_NAME_IN_CODE.match(text, start) and _names_credential(shown[1]))
    ):
        return _keys_on_line(text, shown.end(), label, stated=True)
    stop = _NOTE_END.search(text, start, start + _LONGEST_NOTE)
    note = text[start : stop.start() if stop else start + _LONGEST_NOTE].strip()
    goes_on = stop is not None and stop[0] not in "\"'"
    explains = _korean_note(note)
    stated = explains and _STATED.search(note) is not None
    stated = stated or _SENDS_TO_LIST.fullmatch(note) is not None
    if _rule(note) or _sentence(note):
        return _keys_on_line(text, stop.start(), label, stated=stated) if stop and goes_on else []
    expression = _expression(text, start)
    if not _ends_at(text, start + len(expression)):
        return None
    if re.search(r"[A-Za-z]-?\d", expression):
        for names in (_CONFIG_NAME, _TERM):
            expression = names.sub(lambda name: re.sub(r"\d", "n", name[0]), expression)
    line = expression.split("\n", 1)[0]
    end = None if _TYPE_CALL.match(expression) else _type_end(expression)
    if end is not None:
        default = _DEFAULT.match(expression, end)
        if default:
            return _spans_at(text, start + default.end(), label, code=True)
        rest = line[end:]
        return [] if _AFTER_TYPE.match(rest) and _plain(rest) else None
    if _status(note) or _status(line.strip()):
        schema = _SCHEMA.match(text, start) is not None and _plain(_TERM.sub("", line))
        return _keys_on_line(text, start, label, explained=schema, stated=not schema)
    if explains:
        return _keys_on_line(text, stop.start(), label, stated=stated) if stop and goes_on else []
    said = _ASIDE.split(note, maxsplit=1)[0]
    if said != note and _korean_note(said):
        return _keys_on_line(text, start + len(said), label, stated=True)
    placeholder = _PLACEHOLDER.match(line) or _BOUND.match(line)
    if placeholder and _ends_at(line, placeholder.end()):
        return [] if line.startswith("$") or _plain(line[placeholder.end() :]) else None
    listed = _LIST.match(expression)
    if listed and _ends_at(expression, listed.end()):
        return _hidden_literals(start, listed[0])
    braces = _BRACES.match(expression)
    if braces and _ends_at(expression, braces.end()):
        if ":" not in _LITERAL.sub("", braces[0]):
            return _spans_at(text, start + 1, label, code=code)
        return _hidden_literals(start, braces[0]) if _structure(braces[0]) else None
    operand = _OPERAND.match(expression)
    if operand:
        return _spans_at(text, start + operand.end(), label, code=code)
    chain = _CHAIN.match(expression)
    if chain is None or not _ends_at(expression, chain.end()):
        return None
    skeleton = _LITERAL.sub("", expression)
    rest = _NESTED.sub("", _COMMENT.sub("", _LITERAL.sub("", expression[chain.end() :])))
    number = r"\d{4}" if re.match(r"[^\S\n]+[가-힣]", rest) else r"\d"
    outside = re.search(r"\d", _NESTED.sub("", _LITERAL.sub("", chain.group())))
    name = re.sub(r"\s+(?=\.)", "", chain.group())
    if (
        _mixed(skeleton)
        or outside
        or re.search(number, rest)
        or not _refers(name, label if code else "")
    ):
        return None
    return _hidden_literals(start, expression)


def _argument_line(text: str, before: str, match: re.Match[str]) -> bool:
    """Whether ``api_key=api_key,`` is an argument of a call or an object that is still open."""
    if not _ARGUMENTS.fullmatch(before) or not _ARGUMENT_LINE.match(text, match.end()):
        return False
    depth = 0
    for char in reversed(text[max(0, match.start() - _LONGEST_CALL) : match.start()]):
        if char in ")]}":
            depth += 1
        elif char in "([{":
            if not depth:
                return True
            depth -= 1
    return False


def assigned_spans(text: str, match: re.Match[str]) -> list[Span]:
    """Where the value of ``password: …`` or ``api_key = …`` holds a secret."""
    index = match.lastindex or 0
    start, end = match.span(index)
    value = match.group(index)
    if _MASKED.fullmatch(value):
        if index < 3:
            return []
        rest = [] if value in MASKED_VALUES else _keys_on_rest(text, end)
        return [*rest, *_below_line(text, end, match[0])]
    rest = _ESCAPED_QUOTE.match(text, end - 1) if index < 3 else None
    if rest and value == "\\":
        return [(start, rest.end())]
    if _NOTHING.fullmatch(value) or _BLOCK.fullmatch(value):
        given = "*" not in value and "•" not in value
        below = given and below_label(text, end, match[0])
        if below or not _BLOCK.fullmatch(value) or _MASKED_BELOW.match(text, end):
            return below or []
    if _KEY_FILE.match(text, match.start()):
        return []
    line_start = text.rfind("\n", max(0, match.start() - _LONGEST_NOTE), match.start()) + 1
    before = text[max(line_start, match.start() - _LONGEST_NOTE) : match.start()]
    if index < 3:
        if _BETWEEN_STRINGS.fullmatch(value):
            return []
        chosen = _CHOICE.search(before) and re.search(r"[\"']\s*:", text[match.start() : start])
        if describes(value) or (chosen and _CHOSEN.fullmatch(value)):
            return []
        return [(start, rest.end() if rest else end)]
    operator = _OPERATOR.match(text, start)
    at = operator.end() if operator else start
    code = (
        operator
        or before.endswith(".")
        or before.count("{") > before.count("}")
        or text.startswith("{", at)
        or _CALL_ARGUMENT.search(before)
        or re.search(r"[\"'][ \t]*[:=][ \t]*\Z|[ \t]=[ \t]+\Z", text[match.start() : start])
        or _argument_line(text, before, match)
    )
    label = text[match.start() : start]
    found = _spans_at(text, at, label, code=bool(code))
    if found is not None:
        return found
    token = _SHOWN.match(text, at + 1) or _TOKEN.match(text, at)
    if token is None:
        return [(start, end)]
    if re.search(r"\d", token[0]):
        listed = _below_line(text, token.end(), label, valued=True, shown=token.end())
        return [token.span(), *_keys_on_rest(text, token.end()), *listed]
    return [token.span(), *_keys_on_line(text, token.end(), label, flagged=True)]

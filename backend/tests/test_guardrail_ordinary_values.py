"""The default policy blocks credentials, not the code and rules that talk about them."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.guardrails.actions import Applied, apply
from app.guardrails.checkpoint_input import require_unattended_input
from app.guardrails.detectors import (
    argument_findings,
    detect,
    end_of_stream,
    mask_secret_spans,
)
from app.guardrails.policy import resolve
from app.guardrails.rules import BUILTIN_TEMPLATES, Action, Rule, RuleSet, Stage
from app.guardrails.stream import BURST, LOOKBACK, StreamRedactor
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.test_guardrail_detectors import _NUMBERED
from tests.test_guardrail_middleware import _model, _run, _stored

LOGIN = "def login(username: str, password: str) -> bool:"
CODE = f"""로그인 예시입니다.

```python
class LoginRequest(BaseModel):
    username: str
    password: SecretStr

class User(Base):
    username: Mapped[str] = mapped_column(String(50), unique=True)
    password: Mapped[str] = mapped_column(String(255))

{LOGIN}
    user = find_user(username)
    return user is not None and verify(password=password, hashed=user.password)

client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
```

- 비밀번호: 8자 이상, 영문과 숫자를 함께 써 주세요.
- API 키: 관리자 콘솔에서 발급합니다.
- AWS_SECRET_ACCESS_KEY: process.env.AWS_SECRET_ACCESS_KEY
- 요청 주소: https://api.example.com/v1/items?key=<YOUR API KEY>&page=1
- 참고 자료: sk-telecom-quarterly-earnings-call.docx
- 참고 기사: https://news.example.com/sk-hynix-posts-record-operating-profit-2026
"""


def _json(text: str) -> str:
    body = f"접속 안내\n{text}\n다음 줄입니다.\n"
    return json.dumps({"http_status": 200, "body": body}, ensure_ascii=False)


def _json_in_json(text: str) -> str:
    return json.dumps({"result": _json(text)}, ensure_ascii=False)


AS_RETURNED = pytest.mark.parametrize(
    "returned", [str, _json, _json_in_json], ids=["text", "JSON", "JSON in JSON"]
)


@AS_RETURNED
@pytest.mark.parametrize(
    "text",
    [
        LOGIN,
        "async def signup(email: EmailStr, password: SecretStr) -> User:",
        "type Props = { apiKey: string | null }",
        "password: Optional[str] = None",
        "password: Mapped[str] = mapped_column(\n    String(255), nullable=False\n)",
        "password = models.CharField(max_length=128)",
        "password: z.string().min(8)",
        '"password": {"type": "string", "minLength": 8, "description": "로그인 비밀번호"}',
        "password: string (필수)",
        'api_key = os.environ["MY_KEY"]',
        'api_key: str = os.getenv("OPENAI_API_KEY", "")',
        "client = OpenAI(api_key=settings.openai_api_key)",
        "self.password = password",
        "User(email=email, password=hash_password(password))",
        "const password = req.body.password;",
        "apiKey: process.env.OPENAI_API_KEY,",
        "<PasswordInput password={password} />",
        "password: ${{ secrets.DB_PASSWORD }}",
        'password: "{{ vault_db_password }}"',
        "mysql -u root --password=$MYSQL_ROOT_PASSWORD",
        "if password == confirm_password:",
        'api_key="YOUR_API_KEY"',
        "SELECT id FROM users WHERE email = ? AND password = ?",
        'password = getpass.getpass("Password: ")',
        "비밀번호: 8자 이상, 영문과 숫자를 함께 써 주세요.",
        "비밀번호: 4자리 숫자",
        "패스워드: 사내 규정에 따라 분기마다 변경",
        "Password: must be 8-64 characters long.",
        "password: required",
        "비밀번호: 어떻게 바꾸나요?",
        "비밀번호: 변경했습니다",
        "API 키: 관리자 콘솔에서 발급합니다.",
        "https://finance.example.com/item/main?code=005930",
        "https://finance.example.com/item/main?code=005930를 분석해 주세요.",
        "https://example.com/fx?code=KRW",
        "https://example.com/isin?code=KR7005930003&page=2",
        "https://example.com/pairs?code=BTC-USD",
        "https://example.com/help?code=NOT_FOUND",
        "https://example.com/help?code=HTTP_ERROR",
        "https://example.com/authors?code=KR",
        "https://example.com/presets?code=KRW",
        "https://example.com/registry?code=KR",
        "로그인(login) 뒤 https://finance.example.com/item/main?code=005930을 여세요.",
        "https://news.example.com/sk-hynix-posts-record-operating-profit-2026",
        "https://news.example.com/2026/12/sk-hynix-hbm4-mass-production.html 요약해 줘",
        "https://example.com/blog/how-sk-hynix-overtook-its-rivals-in-memory?page=2",
        "출처: https://example.com/sk-innovation-and-sk-ens-complete-merger.",
        "sk-telecom-quarterly-earnings-call.docx를 번역해 주세요.",
        "![](images/sk-on-battery-plant-tennessee.png)",
        "AWS_SECRET_ACCESS_KEY: ${{ secrets.AWS_SECRET_ACCESS_KEY }}",
        "AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY aws s3 ls",
        "AWS_SECRET_ACCESS_KEY=\nAWS_REGION=ap-northeast-2",
        'AWS_SECRET_ACCESS_KEY=""',
        "AWS_SECRET_ACCESS_KEY:\n  콘솔에서 발급합니다.",
        "client(aws_secret_access_key=settings.aws_secret_access_key)",
        "export GOOGLE_APPLICATION_CREDENTIALS=/app/service-account.json",
        'GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/gcloud/key.json"',
        "GOOGLE_APPLICATION_CREDENTIALS: key.json 으로 두면 되나요?",
        "https://api.example.com/v1/weather?city=Seoul&api_key=YOUR_API_KEY",
        'curl "https://api.example.com/v1/users?token=$ACCESS_TOKEN"',
        "`https://api.example.com/items?access_token=<access_token>`로 호출합니다.",
        "DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/app",
        "mongodb://<username>:<password>@cluster0.example.net/test",
        "https://user:$TOKEN@git.example.com/team/repo.git",
        "비밀번호: 다른 서비스에서 쓰던 것을 그대로 쓰지 마세요.",
        "비밀번호: SHA-256으로 해시해서 저장합니다.",
        "비밀번호: 왜 자꾸 틀렸다고 나올까요?",
        "비밀번호: 영문과 숫자 조합",
        "초기 비밀번호: 사번 뒤 네 자리와 생년월일입니다.",
        "API 키: Google Cloud 콘솔에서 만듭니다.",
        "API 키: 유효 기간이 지나면 401이 나오나요?",
        "| password | 비밀번호: 화면에는 점으로만 보입니다. |",
        "Password: never written to the logs.",
        "Password: if you forget it, click the reset link.",
        "API key: one per team, rotated every quarter.",
        "API key: found under Settings > Developer.",
        "API key: billing must be enabled before you can create one.",
        "Invalid API key: please check your configuration 이라고 나오는데 원인이 뭘까요?",
        '"password": "Please enter your password"',
        "password: z\n    .string()\n    .min(8)",
        "password: Annotated[str, Field(min_length=8)]",
        'api_key = config.get("openai", "api_key")',
        "password: process.env.NODE_ENV === 'test' ? '' : getPassword(),",
        "'password' => Hash::make($request->password),",
        "api_key = hashlib.sha256(raw.encode()).hexdigest()",
        "User.create({ email, password: hashed })",
        "password: !Ref DBPassword",
        "password: *default_password",
        're.search(r"password=(\\S+)", line)',
        "https://example.com/list?key=created-at",
        "비밀번호: 최초 로그인 후 직접 설정",
        "초기 비밀번호: 사번 뒤 네 자리",
        "API 키: 팀장 승인 후 발급",
        "- API 키: 분기마다 교체, 담당은 플랫폼팀",
        "API key: 32-character hexadecimal string, shown once at creation",
        "- password: 사용자 비밀번호(해시로 저장)",
        "- 비밀번호: 공백만 입력 → 오류 문구 표시",
        "지금은 '비밀번호: 필수 입력'이라고 나와.",
        'password = "<set in production>"',
        'api_key: SecretStr = SecretStr("")',
        "초대 링크는 `/invite?token=<초대 토큰>` 형태입니다.",
        "SLACK_BOT_TOKEN=xoxb-your-token",
        "TAVILY_API_KEY=tvly-" + "x" * 32,
        "TAVILY_API_KEY=tvly-dev-" + "x" * 32,
        "TAVILY_API_KEY=tvly-YOUR-API-KEY-GOES-HERE-NOW",
        "GOOGLE_API_KEY=AIzaSy" + "X" * 33,
        "비밀번호: 8자에서 12자로 상향 → 3월 적용",
        "비밀번호: 해시로 저장합니다 → bcrypt 12회",
        "비밀번호: 평문으로 저장하지 않습니다 → sha256 사용",
        "| 비밀번호: 필수 입력 | varchar(255) |",
        "비밀번호: 정책 변경 → PROJ-1234 참고",
        "비밀번호: 정책 변경\nPROJ-1234",
        "API 키: 관리자 콘솔에서 발급 → v3.12.4부터 지원",
        "비밀번호: 확인 시간 단축 → 30ms/200ms",
        "비밀번호: 분실 신고 → help2@example.com",
        "비밀번호: 암호화하여 저장합니다 → AES-256-GCM",
        "비밀번호: 필수 | min_length=12",
        "비밀번호: 컬럼 길이 변경 → varchar(255)로 변경",
        "비밀번호: 초기화 방법 → `reset_password_v2.sh` 실행",
        "password: must be at least 12 characters | RFC-8265",
        "API 키: `X-API-Key` 헤더로 전달",
        "비밀번호: 1Password 공유 금고 참고",
        "비밀번호: SSO 사용",
        "비밀번호: 변경 완료 → 2026-12-01T09:00:00Z",
        "비밀번호: 없음 (차량 번호만 입력)",
        "비밀번호:\u00a0영문과 숫자를 섞어 8자 이상",
        "비밀번호: 영문, 숫자, 특수문자를 섞어 열 자 이상",
        "비밀번호: 전화번호처럼 추측하기 쉬운 값은 거절됩니다",
        "API 키: 만료됨이라고 뜨는데 어디서 갱신해?",
        "api key: API 키",
        "raise ValueError('비밀번호: 서로 다릅니다')",
        "password: str | None = Form(None)",
        "password: see 1Password",
        "password: required (min-length-8)",
        "api_key: required | header X-API-Key | since v1.4.0",
        "API key: Not required",
        'client = TavilyClient(api_key="tvly-YOUR_API_KEY")',
        'client = OpenAI(api_key="sk-proj-...")',
        'genai.configure(api_key="AIza...")',
        "비밀번호: -",
        "비밀번호: - / 아이디: admin",
        "비밀번호: -\nAPI 키: -\n담당: 플랫폼팀",
        "비밀번호: - (미설정)",
        "비밀번호: - 8자 이상\n- 특수문자 포함",
        "password: - required",
        "API 키: 발급 예정",
        "API 키: - 발급 예정",
        "API 키: 승인 대기",
        "비밀번호: 변경 전",
        "비밀번호: 검토 중",
        'if password == "\\"":',
        "API_KEY=\nBASE_URL=http://localhost:8000",
        "PASSWORD=\nCOMMIT=8f3a2c1d9b",
        "비밀번호: 만료 기간 변경 → 90days",
        "비밀번호: 초기화 문의 → T.02-1234-5678",
        "비밀번호: 재설정 링크 → bit.ly/3kT9xQz",
        "비밀번호: 해시 방식 변경 → AES256",
        "비밀번호: 해시 방식 변경 → aes-256-gcm",
        "API 키: 서명 방식 변경 → Ed25519",
        "비밀번호: 정책 적용 대상 → Windows11",
        "비밀번호: 정책 변경 → ISO27001",
        "비밀번호: 컬럼 이름 변경 → password2",
        "비밀번호: 설정 위치 변경 → config2.yaml",
        "비밀번호: 정책 변경 → 2026-12-ab",
        "비밀번호: 재설정됨 → 3f9a1c2 서버에서 확인",
        "비밀번호: 정책 변경 → 운영 web-prod-01",
        "비밀번호: 정책 변경 → hanbit-stg-01",
        "비밀번호: 형식 변경 → [A-Z]{4}[0-9]{4}",
        "비밀번호: 형식 변경 → [a-z]\\d{4}",
        "비밀번호:\n^(?=.*[A-Z]).{8,}$",
        "password:\n- argon2id\n- bcrypt",
        "비밀번호:\n- 담당자: kim2024\n- 서버: db-prod-01",
        "password: |\n  [비밀값]",
        "비밀번호: |\n  **[비밀값]**",
        '{"비밀번호: ": ""}',
        '{"password:": "", "page": 2}',
        "비밀번호: 관리자 초기화 → INC0012345 티켓 참고",
        "비밀번호: 변경 완료 → INC0012345",
        "비밀번호: 이미지 변경 → nginx@1.27.3",
        "비밀번호: 강조 색 변경 → #3f9a1c",
        "비밀번호: 문의 → #help-desk-2026",
        "비밀번호: 재설정 → digest: 3f9a1c2d4e5f6a7b",
        "비밀번호: 재설정 → image=app@sha256:3f9a1c2d4e5f6a7b",
        "비밀번호: 설정 위치 변경 → settings.db_password_v2",
        "비밀번호: 정책 변경\n담당 kim2024, 서버 web-prod-01",
        "비밀번호: 정책 변경\nkim2024",
        "비밀번호:\n문의는 #help-desk-2026 채널로",
        "비밀번호:\nPBKDF2-HMAC-SHA256 600,000회",
        "비밀번호:\nargon2id, m=65536, t=3, p=4 설정으로 저장",
        "비밀번호:\nPROJ-1234, PROJ-1301 티켓을 보세요.",
        "비밀번호:\nhttps://sso.example.com/reset?lang=ko&step=2 에서 변경",
        "비밀번호:\ndocs/security/password-v2.md#L20",
        "비밀번호:\ntest1234 같은 쉬운 값은 쓸 수 없습니다.",
        "비밀번호:\n커밋 9ccf13b 에서 검증을 추가",
        "비밀번호:\n- 최소 길이: 12\n- 만료: 90일",
        "비밀번호:\n```\nmin_length = 12\nmax_age_days = 90\n```",
        "비밀번호:\n**20261229** 이후 다시 설정",
        "비밀번호: 정책 변경 → 02-1234-5678",
        "password:\n  type: string\n  minLength: 8\n  maxLength: 72",
        "password:\n  $ref: '#/components/schemas/PasswordV2'",
        "API 키:\n요청 ID 550e8400-e29b-41d4-a716-446655440000 에서 401",
        "API 키:\nx-request-id: req_011CVa8hQ2xYz7",
        "API 키:\nnpm install @anthropic-ai/sdk@0.33.1",
        "API 키:\nkey_id=12, name=prod-key-2",
        "API 키:\nsettings.openai_api_key_v2",
        "API 키: 전달 방법 변경 → sslCtx2 설정 참고",
        "PASSWORD=\nDB_HOST=db-3.internal\nDB_PORT=5432",
        "PASSWORD=\nexport DB_HOST=harbor2231",
        "api_key: sk-...a1B2",
        "비밀번호: ********a1",
        'AWS_SECRET_ACCESS_KEY="[비밀값]\n',
        "비밀번호: 암호 방식 변경 → ARIA256",
        "비밀번호: 정책 변경 → 20261229",
        "비밀번호: 분실 신고 → 0212345678",
        "비밀번호: 변경 완료 → Notion",
        "비밀번호:\nSHA-256과 salt(16bytes)로 해시해 저장합니다.",
        "비밀번호:\n담당: 플랫폼팀 (help2024@example.com)",
        "비밀번호:\n${DB_PASSWORD2}",
        "password: Option<SecretString>,",
        "password: |\n  운영: [비밀값]\n  개발: 별도 요청",
        "API 키: 환경변수로 넣습니다.\nOPENAI_BASE_URL=http://localhost:8000/v1",
        "API key:\nscopes: read:items, write:items2",
        'api_key:\n  os.environ["OPENAI_API_KEY2"]',
        "API_KEY=\nBUILD_TAG=Zx81kLmN2pQ9",
        "PASSWORD=\nkim2024",
        "비밀번호:\n호스트: orders-db.c9akciq3xyz.ap-northeast-2.rds.amazonaws.com",
        "비밀번호: 별도 공유\n주소: cluster0.a1b2c.mongodb.net",
        "비밀번호: 별도 공유\n모델: qwen2.5:14b",
        "비밀번호: 별도 공유\n인스턴스: i-0a1b2c3d4e5f67890",
        "비밀번호: 담당자에게 문의\n파드: orders-api-7d9f8b6c5-x2k4q",
        "비밀번호: 별도 문의\n예) Abcd1234!",
        "API 키: 별도 공유\ntrace 4bf92f3577b34da6a3ce929d0e0e4736",
        "api_key:\n  model: gpt-4o-2024-08-06",
        "Password:\nops@bastion-01:~$ docker compose restart app2",
        "비밀번호: 해시 방식 변경 → pbkdf2-sha256",
        "비밀번호: 접속 주소 변경 → orders.a1b2c.example.com",
        "비밀번호: 정책 변경 → orders-api-7d9f8b6c5-x2k4q",
        "비밀번호: 모델 변경 → qwen2.5:14b",
        "비밀번호: 정책 변경 → m5.xlarge",
        "비밀번호: 정책 변경 → HARBOR-2231",
        "비밀번호:\n- 장비: SM7S928N1",
        "비밀번호: 별도 공유\n- 경로: Zx81kLmN2pQ9",
        "API 키: 재발급 실패 → trace: 4bf92f3577b34da6",
        "비밀번호: 정책 변경 → i-0a1b2c3d4e5f67890",
        "비밀번호: 정책 변경 → PostgreSQL16",
        "비밀번호: 정책 변경 → LDAPv3",
        "비밀번호: 정책 변경 → requireHTTPS2",
        "비밀번호: 정책 변경 → ChaCha20-Poly1305",
        "비밀번호: 정책 변경 → NIST800-63B",
        "비밀번호: 저장 방식 변경 → vault2",
        "비밀번호: 재설정 안내 | WindowsServer2022 |",
        "비밀번호: 변경 완료 → PBKDF2WithHmacSHA256",
        "비밀번호: 변경 완료 → PROJ-1234 확인하세요",
        "비밀번호: 변경 완료 → PROJ-1234 로 옮겼습니다",
        "API 키: 서명 방식 변경 → SHA256withRSA",
        "API 키:\nsecp256k1 곡선을 씁니다",
        "enable\nPassword:\nSW-CORE-01#show version",
        "Username: ops\nPassword:\nR1>enable",
        "Password:\nCORE-R1(config)#hostname A1",
        "비밀번호: 아래 서버는 이번 주에 바꿉니다\n- ldap-kr-01\n- mail-relay-02",
        "비밀번호: 아래 계정은 90일이 지나 만료되었습니다.\n- user01\n- admin2",
        "비밀번호: 아래 장비는 제외합니다\n- AX3000M\n- SM-S928N",
        "비밀번호: 다음 항목은 점검에서 제외\n- PostgreSQL16",
        "비밀번호: 아래 브랜치에 반영했습니다.\nfeature/AUTH-2291-password-policy",
        "비밀번호: 다음 커밋에서 수정했습니다.\n9f3c2ab",
        "Password: the following servers will be rotated on Friday.\n- ldap-kr-01",
        "비밀번호: 확인 방법 → 공유기 뒷면 스티커 (모델 AX3000M)",
        "비밀번호: 변경 필요 → SM-S928N 사용자만 해당",
        "비밀번호: 변경 요청 접수 → REQ20417",
        "비밀번호: 변경 화면 위치 → 설정 > 보안 > Room1207",
        "Password:\nSW-CORE-01#\nSW-CORE-01#show run",
        "비밀번호: 변경 요청 (티켓: OPS2231)",
        "비밀번호: 아래 계정의 권한을 회수했습니다\n- user01",
        "비밀번호: 다음 주에 바꿉니다\n- user01",
        "비밀번호: 아래 3대 서버는 이번 주에 바꿉니다\n- ldap-kr-01\n- mail-relay-02",
        "비밀번호: 아래와 같습니다.\nAPI 키: 변경 → console2024",
        "비밀번호: 변경 완료\n- server2019 재시작",
        "비밀번호: 변경 완료:\n- 서버: server2019\n- 담당: kim2024",
        "비밀번호: [비밀값]\n담당 → kim2024",
        "비밀번호: **[비밀값]**\n확인 부탁드립니다",
        "password: required, order: 48291033",
        "password: required (min 8), ask kim2024",
        "- 비밀번호: 별도 공유\n- 시리얼: R9TX30ABCDE\n- MAC: 3C:6A:A7:12:9F:0B",
        "- 관리자 비밀번호: 없음\n- SSID: HC_5G_A1B2\n- 채널: 자동",
        "- API 키: 별도 공유\n- 앱 ID: cli_a1b2c3d4e5",
        "- 비밀번호: [비밀값]\n- 시리얼: R9TX30ABCDE",
        "- 비밀번호:\n- 자산 태그: R9TX30ABCDE\n- 랙: Rk7mZq2Lp9",
        "비밀번호: 별도 공유\n- 공용: kiosk01\n- 단축키: Ctrl+F12\n- 해상도: 1920x1080",
        "비밀번호: 서버별 목록\n- 운영 서버: 10.20.30.1",
        "비밀번호: 서버별로 다름",
        "비밀번호: 지점별 상이함 (담당자에게 문의)",
        "비밀번호: [비밀값] (web-prod-01)",
        "비밀번호: [비밀값], 서버는 web-prod-01, 버전은 v3.12.4",
        "SW1>en\nPassword:\nSW1#sh run",
        "Password:\nSW1(config)#int gi0/1",
        "Password:\nsw3f-01#",
        "Password:\nadmin@SRX300-HQ> show interfaces terse",
        "Password:\n<S5720-HQ>display version",
        "Password:\nFGT60F-HQ # get system status",
        "Password:\nbash-4.2$ whoami",
        "Password:\nops2@web01 ~ % ls",
        "Password:\nC:\\Users\\ops2>ipconfig /all",
        "비밀번호: 아래 운영 서버는 이번 주에 바꿉니다.\n- ldap-kr-01\n- mail-relay-02",
        "비밀번호: 아래 퇴사자 계정은 오늘 잠갔습니다.\n- kim2024\n- lee2023",
        "비밀번호: 아래 신규 입사자는 이번 주에 바꿉니다\n- kim2024",
        "비밀번호: 아래 두 서버는 제외합니다.\n- ldap-kr-01",
        "Password: the following 3 hosts were rotated.\n- ldap-kr-01",
        "Password: please rotate it on the servers below.\n- ldap-kr-01",
        "비밀번호: 변경 요청 → FortiGate60F",
        "비밀번호:\n- 커밋: 3f9a2b1c",
        "비밀번호:\n- 시리얼: R9TX30ABCDE",
        "비밀번호:\n- 해상도: 1920x1080",
        "비밀번호:\n- 단축키: Super+F12",
        "비밀번호: 변경 이력\n1) 10/02 kim2024 요청",
        "| 3 | `password: string` 꼴의 제목 |\n| 4 | 정리 |\n| 5 | 이전 코드(`3fb70c83b`) |",
        "비밀번호: 재발급 절차\n1. 사번 입력",
        "비밀번호: 아래 환경 변수로 설정\n- DB_NAME: moldy2",
        "비밀번호: 점검 결과 아래와 같습니다.\n- Oracle19c: 양호\n- web2024: 교체 예정",
        "비밀번호: 아래와 같습니다\n- 캐시: Redis7\n- 저장소: Oracle19c",
        "Password: see below\n- scrypt N=2^17",
        "비밀번호: 신청자 정보\n- kim2024\n- lee2023",
        "비밀번호: 아래 담당자 참고\n- kim2024\n- lee2023",
        "비밀번호: 아래 안내 참고\n- 문서 열기: 생년월일 6자리\n\n■ 제출 서류\n- 견적서: Q2026-118",
        "비밀번호: 초기화 대상 계정 내역\n- kim2024",
        "비밀번호: 변경 대상은 아래와 같습니다\n- kim2024",
        "비밀번호: 아래 표 참고\n| kim2024 | 플랫폼팀 | 3412 |",
        "비밀번호: 담당자 정보입니다\n- kim2024\n- lee2023",
        "비밀번호:\n주최: kim2024\n장소: HallA1",
        "비밀번호: 점검 결과는 아래와 같습니다.\n\n| 서버 | 담당 |\n|--|--|\n| web01 | kim2024 |",
        "비밀번호: 지점별 담당자에게 문의\n| 지점 | 담당자 계정 |\n|--|--|\n| 본사 | kim2024 |",
        "비밀번호: 아래 표 참고\n| 이름 | 학번 |\n|--|--|\n| 이서연 | 20265678 |",
        "비밀번호: 부서별 현황\n| 부서 | 계정 수 |\n|--|--|\n| 전체 | 124510 |",
        "비밀번호: 아래 참고\n사업자번호를 입력하세요.\n\n- 공급가액: 12500000\n- 세액: 1254730",
        "Password: stored as follows.\n- Iterations: 600000\n- Salt: 16 bytes",
        "비밀번호: 아래로 문의 주세요.\n- 본사: 내선 3412\n- 야간: 15881234",
        "비밀번호: 아래 참고 (문자로 안내)\n\n■ 배송 정보\n- 송장: 123456789012",
        "비밀번호: 아래 참고\n(최초 접속 시 본인이 설정)\n\n■ 교육 과정\n- 1일차: SEC101",
        "- 접속: https://meet.example.com/abc\n- 비밀번호: 아래 참고\n- 진행: kim2024",
        "회의 주소: 본관 3층\n비밀번호: 아래 참고\n주최: kim2024\n장소: HallA1",
        "비밀번호: 변경 완료\n- 운영체제: Rocky9\n- 개발팀: kim2024",
        "비밀번호: 변경 완료\n- 개발 서버: web2024\n- 신규 담당: kim2024",
        "비밀번호: 변경 완료\n- 개발자: kim2024",
        "비밀번호: 아래 제품별로 관리합니다.\n- DB: Tibero7\n- 백업: NetBackup10\n- 부산: 2027Q1",
        "비밀번호: 아래 규칙으로 저장합니다.\n- 형식: base64url",
        "비밀번호: 인코딩 변경 완료 → base64url",
        "비밀번호: 아래 표 참고\n| 지점 | 비번 | 비고 |\n|--|--|--|\n| 본사 | 미정 | floor2024 |",
        "비밀번호: 아래 참고\n- 월 사용료: 1250000\n- 설치비: 350000",
        "비밀번호: 아래 참조\n- 신규 장비: web2024\n- 교체 장비: was2023",
        "비밀번호: 아래 참조\n- 기존 서버: web2023\n- 교체 서버: web2024",
        "비밀번호: 아래 참조\n- 공유기 AX3kQ9m7L 뒷면에 적혀 있음",
        "비밀번호: 아래 참조\n- 배포 9f8e7d6c5b4a 반영",
        "비밀번호: 아래 참고\n- 점검은 web2024 부터 진행합니다\n- 문의는 kim2024 에게 주세요",
        "비밀번호:\nldap-kr-01",
        "Password:\n(venv) ops2@web01:~$ ls",
        "Password:\nbash-4.2# id",
        "Password: servers below are excluded.\n- user01",
        "Password: see below, Table2-1",
        "비밀번호: 아래 계정은 비밀번호를 바꿔야 합니다.\n- kim2024\n- lee2023",
        "비밀번호: 아래 PR에 반영했습니다.\n- orders-api#482",
        "비밀번호: 서버별 별도 공유 (2027-01-08부터)",
        "비밀번호: 서버별로 다름 (2027-01-08부터)",
        "비밀번호: 재설정 안내 → Office2019",
        "비밀번호: 문의 → Room1207",
        "비밀번호: 변경 예정 → K8s1.29",
        "비밀번호: 표시 → Alt+F8",
        "API 키: 재발급 완료 (orders-svc-2)",
        "API 키: 발급 완료 → billing-service-v2",
        "비밀번호: 재설정 요청 → SM-S928N",
        "패스워드: 규칙 강화 → Q1-2027 적용",
        "API 키: 검증 실패 → E40125 오류",
        "비밀번호: 변경 완료 → 3f9a1c2 커밋 참고",
        "비밀번호: 재설정 완료 → OPS2231 티켓",
        "계정: ops_admin2 | 비밀번호: 별도 공유 | 담당: kim2024",
        "| 비밀번호: 없음 | 계정: ops_admin2 |",
        "비밀번호: 별도 공유 → 문의: kim2024",
        "비밀번호: 정책 변경 → 창구: kim2024",
        "비밀번호: 정책 변경 | region = kim2024",
        "비밀번호: 매월 변경, 창구 | kim2024",
        "비밀번호: 매월 변경 / 창구 | kim2024",
        "비밀번호: 매월 변경. 창구 | kim2024",
        "비밀번호: 매월 변경 - 창구 | kim2024",
        "비밀번호: 변경 완료 → web-prod-01:\n- 재시작 완료",
        "비밀번호: 오류 5회 시 잠김 | 창구 kim2024",
        "비밀번호: 부서별.\n감사합니다.",
        "비밀번호: 재설정 필요 | 최종 수정: kim2024",
        "비밀번호: 별도 공유, 시리얼 | R9TX30ABCDE",
        "비밀번호: 변경 완료 | SSID=HC_5G_A1B2",
        "비밀번호: 변경 완료 | commit=a1b2c3d4",
        "Password: not required | user=kim2024",
        "비밀번호: 미변경 계정 목록\n- kim2024\n- lee2023",
        "비밀번호: 초기화 대상 목록\n- user1023",
        "비밀번호: 아래 장비 목록을 확인하세요\n- 운영: ap2024",
        "비밀번호: 변경 대상 계정 목록\n- ops_admin1 → 완료\n- kim2024 / 대기",
        "비밀번호: 아래 참조 | 담당: kim2024",
        "비밀번호: 아래 참조\n- 서버: web-prod-01",
        "비밀번호: 위키 참조\n- 시리얼: R9TX30ABCDE",
        "비밀번호: 다음 달\n- 적용일: 2027-01-08",
        "Password: these are rotated every quarter.\n- ldap-kr-01",
        "비밀번호: 8자 이상, 영문/숫자/특수문자 각각 1개 이상",
        "비밀번호: 영문·숫자·특수문자 조합 10자 이상",
        "비밀번호: 영문+숫자 8자 이상",
        "비밀번호: 영문+숫자 8자 (문의: 내선 1234)",
        "비밀번호: 10~16자리, 영문/숫자/특수문자 2종 이상",
        "비밀번호: 8~16자, 영문 대소문자/숫자/특수문자 포함",
        "비밀번호: 영문 + 숫자 + 특수문자(!@#$%^&* 등) 8자 이상",
        "Password: 8+ chars, upper/lower/number/symbol each at least 1",
        "Password: Use 8 or more characters with a mix of letters, numbers & symbols",
        "비밀번호: 영문과 숫자를 각각 1자 이상 넣어 주세요.\n- 사번: H2024118\n- 노트북: NT950XED",
        "비밀번호: 영문, 숫자를 각각 반드시 한 글자 이상 넣어 주세요.\n- 노트북: NT950XED",
        "보안메일 비밀번호: 아래 참고\n\n- 공급가: 12543010\n- 부가세: 1254301\n- 청구액: 13950331",
        "비밀번호: 아래 참고\n| 이름 | 급여 | 지급액 |\n|--|--|--|\n| 이서연 | 3512340 | 2981250 |",
        "주간 회의를 안내드립니다.\n\n비밀번호: 아래 참고\n주최: kim2024\n장소: HallA1",
        "비밀번호: 아래 참고\n- 방문자 수: 124510\n- 조회수: 9850400",
        "비밀번호: 아래 표 참고\n| 구분 | 규격 |\n|--|--|\n| 노트북 | NT950XED |",
        "비밀번호: 아래 참고\n- 교육 과정: SEC101\n- 상품명: AX3000M",
        "비밀번호: 지점별로 다릅니다.\n- 예외 처리: SEC2026-118\n- 관련 문서: SEC2026-14",
        "비밀번호: 변경 완료\n- 운영 서버: ldap01\n- 신규 담당: kim2024",
        "비밀번호: 아래 참조\nAWS_SECRET_ACCESS_KEY: 별도 문의\n- 영업: kim2024",
        "비밀번호: 지점별\n| 지점 | 지점 코드 | 담당 |\n|--|--|--|\n| 본사 | HQ0001 | kim2024 |",
        "비밀번호: 아래\n| 지점 | 방문객 | 이익 |\n|--|--|--|\n| 본사 | 124510 | 12500300 |",
        "비밀번호: 미변경 계정은 아래와 같습니다.\n- kim2024\n- 보안팀: lee2023",
        "비밀번호: 아래 참고\n- 대여 PC: kim2024\n- 제품: NT950XED\n- 기초 과정: SEC101",
        "비밀번호: 아래\n| 지점 | 납품 제품 |\n|--|--|\n| 본사 | C9300-48P |",
        "비밀번호: 아래 표\n| 항목 | C9200L-24P | C9300-48T |\n|--|--|--|\n| 속도 | 1G | 10G |",
        "보고서 비밀번호: 아래 참고\n\n- 노출수: 9850412\n- 클릭수: 124513\n- 다운로드수: 100218",
        "비밀번호: 아래 참고\n| 지점 | Sprint48 |\n|--|--|\n| 본사 | 완료 |",
        "비밀번호: 아래 참고\n- 발송 건수: 482913\n- 반복 횟수: 600000",
        "급여 명세 비밀번호: 아래 참고\n- 국민연금: 212850\n- 건강보험: 167020",
        "예산 파일 비밀번호: 아래 참고\n- 계정 과목: 53110200",
        "비밀번호: 변경 완료 (교재: SEC101)",
        "비밀번호: 8자 이상, 90일마다 변경\n- 테스트 계정: qa_user01",
        "보고서 비밀번호: 아래 참고\n- 재생수: 1204513\n- 방문객: 124510",
        "비밀번호: 영문, 숫자 각각 1자 이상 넣도록 정책을 변경했습니다.\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자 각각 1자 필수\n- 적용: erpapp2024",
        "비밀번호: 영문과 숫자를 각각 넣어 주세요.\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특수문자 각각 1개, 총 8자 이상\n- 적용: erpapp2024",
        "비밀번호: 영문과 숫자를 각각 1개, 총 8자 이상\n- 적용: erpapp2024",
        "비밀번호: 대소문자, 숫자, 기호(!@#)를 각각 하나씩 포함\n- 적용: erpapp2024",
        "비밀번호: 대소문자, 숫자, 기호(!@#)를 각각 하나씩 넣어 주세요.\n- 적용: erpapp2024",
        "비밀번호: 대소문자, 숫자, 기호(!@#)를 각각 하나씩 섞어 주세요.\n- 적용: erpapp2024",
        "비밀번호: 대소문자, 숫자, 기호(!@#) 각각 1개 이상\n- 적용: erpapp2024",
        "비밀번호: 기호(!@#)를 각각 1자 이상 넣도록 정책을 변경했습니다.\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특수문자 각각 한 개, 총 8자 이상\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특수문자를 각각 하나, 총 8자 이상\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자 각각 최소 1개, 총 8자 이상\n- 적용: erpapp2024",
        "비밀번호: OTP와 비밀번호가 각각 필요합니다.\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특수문자(!@#$%) 각각 1개씩 필요\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특문 각각 한 글자 필수\n- 적용: erpapp2024",
        "비밀번호: 영문, 숫자, 특수문자(!@#)를 각각 조합\n- 적용: erpapp2024",
        "비밀번호: 해시만 저장\n- 구성: Rf4nHs8vLc3d",
        "비밀번호: 변경 완료\n구성: Rf4nHs8vLc3d",
        "비밀번호: 변경 완료\n- 구성: deploy-7f9c6b5D4x",
        "비밀번호: 변경 완료\n- 노트북: NT950XED\n- 이미지: k2srvg7wme7l",
        "비밀번호: 변경 완료\n- 본사: \\\\nas01\\Rf4nHs8vLc3d",
        "비밀번호: 변경 완료\n- 본사: ArgoCD\n- 판교: k2srvg7wme7l",
        "비밀번호: 재설정했습니다.\n- 오류 코드: Rf4nHs8vLc3d",
        "비밀번호: 임시 발급\n- 형식 예: Rf4nHs8vLc3d",
        "비밀번호: 초기화 완료\n- 담당자: Rf4nHs8vLc3d\n- 구성: Kp7mWq2xZt9b",
        "비밀번호: 변경 완료\n- 모듈: Argon2idHasher",
        "비밀번호: 초기화 완료\n- 운영체제: Windows11Pro",
        "비밀번호: 변경 완료\n- 보고서: Kim2024Lee",
        "비밀번호: 변경 완료\n- 회의록: Rf4nHs8vLc3d",
        "비밀번호: 변경 완료\n- 서명: Rf4nHs8vLc3d\n- 지문: ejwWdEivyKX3",
        "Password: has been changed\n- file hash: Rf4nHs8vLc3d",
        "비밀번호: 변경 완료\n- 라이브러리: Qt6Core",
        "비밀번호: 변경 완료\n| 항목 | 값 |\n|--|--|\n| 스키마 | erpapp2024 |",
        "비밀번호: 변경 완료\n| 서버 | 비밀번호 | 담당 |\n|--|--|--|\n| web02 | 변경함 | kim2024 |",
        "- 비밀번호: 변경 완료\n- 구성: Rf4nHs8vLc3d",
        "비밀번호: 담당자에게 문의\n| 구분 | 이미지 |\n|--|--|\n| 운영 | erpapp2024 |",
        "비밀번호: 변경 완료 (장소: SEC101)",
        "비밀번호: 아래 표 참고\n\n| 서버 | 사용자 |\n|--|--|\n| web01 | kim2024 |",
        "아이디: seoyeon\n비밀번호: 아래 참조\n별칭: kim2024",
        "아이디: seoyeon\n비밀번호: 아래 참조\n장소: 본사 3층\nHallA1",
    ],
)
def test_text_about_a_credential_is_not_a_secret(text: str, returned: Callable[[str], str]) -> None:
    text = returned(text)
    assert [text[f.start : f.end] for f in detect(text, ["common"]) if f.entity == "SECRET"] == []
    assert mask_secret_spans(text) == text


@AS_RETURNED
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password=hunter2", "hunter2"),
        ("비밀번호: qwer1234!", "qwer1234!"),
        ("비밀번호: 1234", "1234"),
        ("password: letmein", "letmein"),
        ("password: mypassword", "mypassword"),
        ("password=password", "=password"),
        ("password: string1234", "string1234"),
        ("password: str&3$G", "str&3$G"),
        ("password: required1!", "required1!"),
        ("password: your_password1", "your_password1"),
        ("password=" + "john.smith1990", "john.smith1990"),
        ("password=$P4SSW0RD", "$P4SSW0RD"),
        ("password: {xY7!k}", "{xY7!k}"),
        ("password: abc(123)!", "abc(123)!"),
        ("connect(password=letmein)", "letmein"),
        ("password: sunshine (at least 8 characters)", "sunshine"),
        ('password: "correct horse battery staple"', "correct horse"),
        ('password: "your dog is cute"', "your dog"),
        ("비밀번호: 하늘1234", "하늘1234"),
        ("비밀번호: 푸른 바다", "푸른"),
        ("비밀번호: 무지개 (8자 이상)", "무지개"),
        ("비밀번호: 하늘바다 입니다", "하늘바다"),
        ("비밀번호: 무지개로 설정해 주세요", "무지개"),
        ("비밀번호: 공유기입니다. 확인해 주세요", "공유기"),
        ("비밀번호: 1234입니다", "1234"),
        ('password == "hunter2"', "hunter2"),
        ('password: str = "hunter2"', "hunter2"),
        ('const apiKey: string = "zq81fictional0042"', "zq81fictional0042"),
        ('password := "hunter2"', "hunter2"),
        ('"password" => "hunter2"', "hunter2"),
        ('api_key = os.getenv("KEY", "real-9x8y7z")', "real-9x8y7z"),
        ('api_key = os.getenv(\n    "KEY",\n    "real-9x8y7z",\n)', "real-9x8y7z"),
        ('"password": {"type": "string", "default": "letmein"}', "letmein"),
        ("API Key: " + "9f8e7d6c5b4a39281706f5e4d3c2b1a0", "9f8e7d6c"),
        ("API Key: " + "8350a464901261dd8b54c3d8331caf702444cb83", "8350a464"),
        ("https://example.com/a?token=005930", "005930"),
        ("https://example.com/cb?code=4/0AX4XfWhFictionalCode1234567890abcdEFGH", "0AX4XfWh"),
        ("https://example.com/cb?code=5d3d1c0ab1e5f7c2d9e8&state=1", "5d3d1c0ab1e5f7c2d9e8"),
        ("https://example.com/cb?code=EIc5bFrl4RibFls1&state=x", "EIc5bFrl4RibFls1"),
        ("https://example.com/cb?code=b5fd32eacc791df", "b5fd32eacc791df"),
        ("https://example.com/cb?code=M.C107_BAY.2.U.0a1b2c3d-4e5f", "BAY.2.U.0a1b2c3d"),
        ("https://example.com/verify?code=482913", "482913"),
        ("https://example.com/email-verification?lang=ko&code=4829301745", "4829301745"),
        ("https://example.com/#/account/activation?code=482913", "482913"),
        ("https://example.com/password/reset?code=AB12CD", "AB12CD"),
        ("https://login.example.com/?code=482913", "482913"),
        ("https://example.com/auth?code=482913", "482913"),
        ("https://example.com/oauth2/authorize?code=482913", "482913"),
        ("https://example.com/cb?code=482913&state=x", "482913"),
        ("https://example.com/cb?state=x&code=482913", "482913"),
        ("https://example.com/login/device?code=WDJB-MJHT", "WDJB-MJHT"),
        ("https://example.com/device?code=WDJB-MJHT", "WDJB-MJHT"),
        ("키는 sk-hancom-llm-gateway-production 입니다.", "gateway-production"),
        ("https://example.com/ sk-hancom-llm-gateway-production", "gateway-production"),
        ("https://example.com/?next=sk-hancom-llm-gateway-production", "gateway-production"),
        ("https://example.com/sk-hancom-gateway-master-key-2026", "master-key"),
        ("https://example.com/sk-ant-api03-fictional-value-zq81-0042", "fictional-value"),
        ("https://example.com/sk-lf-1a2b3c4d-1111-2222-3333-444455556666", "1a2b3c4d-1111"),
        ("https://example.com/sk-a1b2-c3d4-e5f6-a7b8-c9d0", "a1b2-c3d4"),
        ("sk-qwertyuiopasdfghjklzxcvbnmqwerty.txt", "qwertyuiop"),
        ("AWS_SECRET_ACCESS_KEY=" + "wJalrXUtnFEMI/K7MDENG/fictional0042", "wJalrXUtnFEMI/K7MDENG"),
        ('"AWS_SECRET_ACCESS_KEY": "' + 'wJalrXUtnFEMI/fictional0042"', "wJalrXUtnFEMI"),
        ("aws_secret_access_key = " + "wJalrXUtnFEMI/fictional0042", "wJalrXUtnFEMI"),
        ('GOOGLE_APPLICATION_CREDENTIALS={"private_key_id": "zq81fictional0042"}', "zq81"),
        ("https://api.example.com/items?token=letmein", "letmein"),
        ("https://api.example.com/items?key=YOUR_API_KEY_zq81fictional", "zq81fictional"),
        ("postgresql://user:s3cretPass@localhost:5432/app", "s3cretPass"),
        ("postgresql://moldy:password@db.example.com:5432/app", ":password@"),
        ("https://user:$P4SSW0RD@git.example.com/team/repo.git", "$P4SSW0RD"),
        ("비밀번호: moonlight 로 바꿔 두었어요", "moonlight"),
        ("비밀번호: Moonlight 쓰시면 됩니다", "Moonlight"),
        ("비밀번호: 봄바람 (바꾸지 마세요)", "봄바람"),
        ("비밀번호: 봄바람이라고 적으면 됩니다", "봄바람"),
        ("비밀번호: 8자 이상이고 지금은 abcd1234 입니다", "abcd1234"),
        ("API 키: 운영 zq81-prod-0042, 시험 zq81-test-0043", "zq81-test-0043"),
        ("password: moonlight for the staging server", "moonlight"),
        ("password: moonlight, please do not share", "moonlight"),
        ("password: correct horse battery staple", "correct horse"),
        ("password: the quick brown fox", "the quick"),
        ("password: stored in the vault as hunter-2-prod", "hunter-2-prod"),
        ("password: required (hunter22)", "hunter22"),
        ('password = b"hunter2"', "hunter2"),
        ('password = config.get("db", "hunter22")', "hunter22"),
        ("https://example.com/list?key=" + "zq81fictional0042", "zq81fictional0042"),
        ("https://example.com/signup?code=482913", "482913"),
        ("https://example.com/invite?code=AB12CD", "AB12CD"),
        ("https://example.com/otp?code=482913", "482913"),
        ("https://example.com/본인확인?code=482913", "482913"),
        (
            "AWS_SECRET_ACCESS_KEY:\n  " + "wJalrXUtnFEMIK7MDENG/fictional0042abcdef",
            "wJalrXUtnFEMIK7MDENG",
        ),
        ('api_key: SecretStr = SecretStr("zq81fictional0042")', "zq81fictional0042"),
        ("비밀번호: hunter22, 최초 로그인 후 직접 설정", "hunter22"),
        ("비밀번호: 최초 hunter22 로 설정", "hunter22"),
        ("지금은 '비밀번호: hunter22'라고 나와.", "hunter22"),
        ("SLACK_BOT_TOKEN=" + "xoxb-your-8412067395-token", "8412067395"),
        ("비밀번호: 아래와 같이 변경 → Harbor!2231", "Harbor!2231"),
        ("| 비밀번호: 관리자 공용 | Pebble-2216 |", "Pebble-2216"),
        ("API 키: 테스트용으로 씁니다 `Zx81kLmN2pQ9`", "Zx81kLmN2pQ9"),
        ("password: it was changed today → Harbor!2231", "Harbor!2231"),
        ("비밀번호: 정책 변경 → or\\f5MEn7", "or\\f5MEn7"),
        ("password: 아래와 같이 변경 → 0qm.eY9eHR@pECfrC, 만료일은 내일", "0qm.eY9eHR@pECfrC"),
        ("API 키: 만료되어 교체함 → 6d2b9e4f7a1c", "6d2b9e4f7a1c"),
        ("비밀번호:\nXk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호:\u00a0Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 아래와 같습니다.\nXk29!aabQ7z", "Xk29!aabQ7z"),
        ('password: `Xk29"aabQ7z`', 'Xk29"aabQ7z'),
        ('password: ["Xk29aabQ7z", "Harbor!2231"]', "Harbor!2231"),
        ('{"password": ["Harbor!2231"]}', "Harbor!2231"),
        ("password: see Harbor!2231", "Harbor!2231"),
        ("비밀번호: 변경 (Harbor!2231)", "Harbor!2231"),
        ("비밀번호: - Harbor2231", "Harbor2231"),
        ("비밀번호: - 무지개우산", "무지개우산"),
        ("password = -- GRANITE-9629 # 임시", "GRANITE-9629"),
        ('api_key: - "Xk29aabQ7z"', "Xk29aabQ7z"),
        ("비밀번호: -\nHarbor2231\n끝", "Harbor2231"),
        ("비밀번호: \\\nHarbor2231\n끝", "Harbor2231"),
        ('export API_KEY="\\"' + '08366cffd0a78045\\""', "08366cffd0a78045"),
        ('password="\\"Harbor 2231\\" && ./run.sh', "Harbor 2231"),
        ('password="p\\"q!Rt82Zx"', "q!Rt82Zx"),
        ("비밀번호: 변경 완료 → GUEST2026", "GUEST2026"),
        ("비밀번호: 변경 완료 → 운영 harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 → 운영 harbor2231, 개발 falcon8812", "falcon8812"),
        ("비밀번호: 정책 변경 → harbor2231 이후 Harbor!2231 사용", "harbor2231"),
        ("비밀번호: 아래와 같이 설정 → DB_PASSWORD=harbor2231", "harbor2231"),
        ("비밀번호:\nharbor2231", "harbor2231"),
        ("비밀번호:\nGUEST2026", "GUEST2026"),
        ("비밀번호:\nXk29!aabQ7z (첫 로그인 후 변경)", "Xk29!aabQ7z"),
        ("비밀번호:\nXk29!aabQ7z(초기)", "Xk29!aabQ7z"),
        ("비밀번호:\nXk29!aabQ7z입니다.", "Xk29!aabQ7z"),
        ("비밀번호:\n- 운영: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("password: |\n  Xk29!aabQ7z", "Xk29!aabQ7z"),
        ('비밀번호:\n  SecretStr("Harbor2231")', "Harbor2231"),
        ("경로 C:\\temp\\a\n비밀번호: str\\n8Kq!2z", "8Kq!2z"),
        ("비밀번호: 변경 완료 → ADMIN1234", "ADMIN1234"),
        ("비밀번호: 교체 완료 → HANUL7788", "HANUL7788"),
        ("비밀번호: 변경 완료 → hanbit2247, 확인 부탁드려요", "hanbit2247"),
        ("비밀번호: 변경 완료 → hanbit2247 확인 부탁드려요", "hanbit2247"),
        ("비밀번호: 변경 완료 → hanulbada", "hanulbada"),
        ("비밀번호: 재설정 → hanbit-2247", "hanbit-2247"),
        ("비밀번호: 재설정 → OFFICE2247", "OFFICE2247"),
        ("비밀번호: 재설정 → 84720193", "84720193"),
        ("비밀번호: 정책 변경, 새 값은 hanbit2247", "hanbit2247"),
        ("비밀번호: 정책 변경 → 운영용 hanbit2247", "hanbit2247"),
        ("비밀번호: 정책 변경 → hanbit2247 # 임시", "hanbit2247"),
        ("비밀번호: 정책 변경 → hanbit2247, 확인 부탁드려요", "hanbit2247"),
        ("비밀번호: 정책 변경 → hanbit2247(초기)", "hanbit2247"),
        ("비밀번호: 정책 변경 → 담당자에게 받은 값: hanbit2247", "hanbit2247"),
        ("비밀번호: 신규발급분\nXk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호:\n• hanbit2247", "hanbit2247"),
        ("비밀번호:\n1) hanbit2247", "hanbit2247"),
        ("비밀번호:\n2. hanbit2247 로 바꿨습니다", "hanbit2247"),
        ("비밀번호: 변경 완료 → Harbor!2231\n요청 req_7Kq2mZx9 처리", "Harbor!2231"),
        ("API 키: 만료되어 교체함 → RldYaYDxJKYQUIH7", "RldYaYDxJKYQUIH7"),
        ("비밀번호: hunter22 / 예비 falcon8812", "falcon8812"),
        ('비밀번호: "Xk29!aabQ7z 입니다.', "Xk29!aabQ7z"),
        ("비밀번호:\n84720193", "84720193"),
        ("비밀번호:\n- 84720193", "84720193"),
        ("비밀번호:\nXk29!aabQ7z 로 바꿨습니다", "Xk29!aabQ7z"),
        ("비밀번호:\n임시 harbor2231 / 다음 주 만료", "harbor2231"),
        ("비밀번호:\n변경 완료 → harbor2231", "harbor2231"),
        ("비밀번호:\n**harbor2231** 로 접속하세요.", "harbor2231"),
        ("비밀번호:\n```\nharbor2231\n```", "harbor2231"),
        ("비밀번호:\n```text\nXk29!aabQ7z\n```\n끝", "Xk29!aabQ7z"),
        ("비밀번호:\n- 운영: Harbor!2231\n- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호:\n운영: Harbor!2231\n개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호:\n1. Harbor!2231\n2. Falcon!8812", "Falcon!8812"),
        ("비밀번호: 아래와 같이 바꿨습니다.\n운영: Harbor!2231\n개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호: 아래와 같이 바꿨습니다.\n새 값은 harbor2231", "harbor2231"),
        ("PASSWORD=\nXk29!aabQ7z", "Xk29!aabQ7z"),
        ("API_KEY=\n운영 Zx81kLmN2pQ9", "Zx81kLmN2pQ9"),
        ('X-API-Key:\ncurl -H "X-API-Key: ' + 'Zx81kLmN2pQ9"', "Zx81kLmN2pQ9"),
        ("비밀번호: 변경 완료 → HARBOR-2231", "HARBOR-2231"),
        ("비밀번호: 변경 완료 → harbor-prod-01, 확인 부탁드려요", "harbor-prod-01"),
        ("비밀번호:\n아래와 같이 바꿨습니다. Xk29@aabQ7z", "Xk29@aabQ7z"),
        ("비밀번호:\nsvc_app / Xk29@aabQ7z", "Xk29@aabQ7z"),
        ("password:\n  value: Harbor@2231", "Harbor@2231"),
        ("password: changed, see below\nNew one is Xk29@aabQ7z for now.", "Xk29@aabQ7z"),
        ("비밀번호:\n- 운영: [비밀값]\n- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호:\n운영 서버: Harbor!2231\n개발 서버: Falcon!8812", "Falcon!8812"),
        ("비밀번호:\n(운영) Harbor!2231\n(개발) Falcon!8812", "Falcon!8812"),
        ("password: see below\nvalue: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같이 바꿨습니다.\n운영 서버: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같습니다.\n| 본사 | Zx81kLmN2pQ9 |", "Zx81kLmN2pQ9"),
        ("비밀번호: 재설정 → 2023-copper", "2023-copper"),
        ("비밀번호: 정책 변경 | harbor2231 |", "harbor2231"),
        ("비밀번호: 변경 완료 | 관리자: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 → KIM2024 이슈 없음", "KIM2024"),
        ("비밀번호: 재설정 필요 (예: Summer2026)", "Summer2026"),
        ("비밀번호: 아래 변경 내역\n- 운영 서버: harbor2231", "harbor2231"),
        ("비밀번호: 변경 목록입니다.\n- 운영 서버: harbor2231", "harbor2231"),
        ("Password: here are the new passwords\n- 운영 서버: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같습니다\n- 빌드: Falcon%8812", "Falcon%8812"),
        ("비밀번호: 아래와 같습니다\n- BUILD=Rk7!mZq2Lp", "Rk7!mZq2Lp"),
        ("비밀번호: 변경 완료 → Harbor=!2231", "Harbor=!2231"),
        (
            "API 키: 확인 " * 6 + "비밀번호: 서버별 목록\n- 운영: harbor2231",
            "harbor2231",
        ),
        (
            "API 키:\n- 메일 - sk-proj-q7fictional0042xk93\n- 지도 - Rk7!mZq2Lp",
            "Rk7!mZq2Lp",
        ),
        ("비밀번호: 정책 변경 (Falcon=8812!)", "Falcon=8812!"),
        ("비밀번호: 아래와 같습니다.\nharbor2231", "harbor2231"),
        ("비밀번호:\nharbor2231 / 다음 주 만료", "harbor2231"),
        ("비밀번호:\nharborv2", "harborv2"),
        ("비밀번호:\nharborv2 / 다음 주 만료", "harborv2"),
        ("비밀번호: 변경 완료 → harborv2", "harborv2"),
        ("비밀번호: 변경 완료 → aes2231", "aes2231"),
        ("password: changed today\nThe new password is harbor2231.", "harbor2231"),
        ("Password: see below, temp Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("Password: case sensitive, Xk29!aabQ7z\nUsername: ops", "Xk29!aabQ7z"),
        ("Password: deprecated, use Xk29!aabQ7z instead", "Xk29!aabQ7z"),
        ("Password: not required, but keep Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("Password: required, default Harbor!2231", "Harbor!2231"),
        ("API key: see below, Zx81kLmN2pQ9", "Zx81kLmN2pQ9"),
        ("비밀번호:\n- 운영: Harbor!2231\n- 계정: ops_admin\n- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호: [비밀값] 목록\n- 운영 서버: Harbor!2231", "Harbor!2231"),
        ("비밀번호: 아래 서버 비밀번호를 바꿨습니다\n- ldap-kr-01: Harbor!2231", "Harbor!2231"),
        ("비밀번호:\n\n- 운영: Harbor!2231\n\n- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호:\n" + "- 운영: Harbor!2231\n" * 40 + "- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호: 변경 (db_password: 유지) → Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 임시 (API 키: 별도) Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 변경 → 신규 장비 Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 아래 서버의 비밀번호를 바꿨습니다\nharbor2231", "harbor2231"),
        ("비밀번호:\nharbor2231#", "harbor2231#"),
        ("비밀번호: 변경 완료:\nharbor2231", "harbor2231"),
        ("비밀번호: 재설정 완료 →\nharbor2231", "harbor2231"),
        ("비밀번호: hunter2\n- 개발: Falcon!8812", "Falcon!8812"),
        ("비밀번호: hunter2\n```text\n- 개발: Falcon!8812\n```", "Falcon!8812"),
        ("비밀번호:\n```text\n- 운영: [비밀값]\n- 개발: Falcon!8812\n```", "Falcon!8812"),
        ("비밀번호:\n```text\n- 계정: ops_admin\n- 개발: Falcon!8812\n```", "Falcon!8812"),
        ("비밀번호:\n- 운영: <redacted>\n- 개발: Falcon!8812", "Falcon!8812"),
        ("password: required → Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("Password: see below | Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 아래 표 참고\n| 비밀번호 | Harbor!2231 |", "Harbor!2231"),
        ("비밀번호: 아래 표와 같습니다.\n| 비밀번호 | harbor2231 |", "harbor2231"),
        ("Password: see the table below.\n| Password | harbor2231 |", "harbor2231"),
        ("비밀번호: 아래 참고\nseoulbridge88", "seoulbridge88"),
        ("비밀번호: 서버별 상이\nHANUL7788", "HANUL7788"),
        ("비밀번호: 공유기 기본값\nOracle123", "Oracle123"),
        ("비밀번호: 방식 변경 → harbor2231", "harbor2231"),
        ("비밀번호: 변경 → KB2024", "KB2024"),
        ("비밀번호: 변경 → Oracle123", "Oracle123"),
        ("비밀번호: 변경 완료 (Ubuntu22)", "Ubuntu22"),
        ("비밀번호:\nhanbit@2024#", "hanbit@2024#"),
        ("비밀번호:\nvpn2024#", "vpn2024#"),
        ("- 비밀번호:\n  - 운영 서버: harbor2231", "harbor2231"),
        ("Password: use the following temporary password for now.\nharbor2231", "harbor2231"),
        ("API 키: required (사유: 만료) → ABC12345", "ABC12345"),
        ("API 키: `MAP_API_KEY` → ABC12345", "ABC12345"),
        ("비밀번호: 은하수별", "은하수별"),
        ("비밀번호: 집값", "집값"),
        ("비밀번호:\n새로 발급 | harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n본사: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n본사 | harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n| 본사 | 운영 | harbor2231 |", "harbor2231"),
        ("비밀번호: 아래 참조\n- 본사 3층 harbor2231 (12월 29일 변경)", "harbor2231"),
        (
            "비밀번호: 아래 참조\n- 회의실 3층 (예약 화면과 출입문 단말기에 함께 사용): harbor2231",
            "harbor2231",
        ),
        ("비밀번호: 매월 변경\n- DB: postgres://a:b@db/app\n- 본사: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 아래 참조\n- DB 서버: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 메일: harbor2231", "harbor2231"),
        ("비밀번호: 아래 항목 참조\n- 본사: harbor2231", "harbor2231"),
        (
            "비밀번호: 아래 참조\n- 본사: harbor2231\n확인 부탁드립니다\n\n- 판교: ocean7742",
            "ocean7742",
        ),
        ("비밀번호: 아래 사항을 참고하세요\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 아래에서 확인하세요\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 접속 서버: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 아래 참조\n본사는 harbor2231 입니다.\n\n- 판교: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참조\n- 본사: 별도 문의\n\n- 판교: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참조\n본사: 별도 문의\n\n- 판교: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참조\n[판교]\n\n- 2층: ocean7742", "ocean7742"),
        ("- 와이파이: guest\n비밀번호: 아래 참조\n- 본사: harbor2231", "harbor2231"),
        (
            "비밀번호: 아래 표\n| 지점 | 담당 |\n|--|--|\n| 본사 | kim2024 |\n"
            "[판교]\n| 2층 | ocean7742 |",
            "ocean7742",
        ),
        ("비밀번호: 아래 참조\n(12월 29일 기준)\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 은하수별로 변경", "은하수별"),
        ("비밀번호: 초기화 완료 (Oracle123)", "Oracle123"),
        ("비밀번호: 확인 완료 `Jenkins123`", "Jenkins123"),
        ("비밀번호: 변경 예정 → Tomcat123", "Tomcat123"),
        ("비밀번호: 변경 완료 (Summer2024 사용)", "Summer2024"),
        ("비밀번호: 변경 완료 (API 키: 별도 발급) → harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 (api_key: none) → Harbor!2231", "Harbor!2231"),
        ("Password: case sensitive, Summer2024", "Summer2024"),
        ("Password: deprecated, use Hancom2024 instead", "Hancom2024"),
        ("Password: ask IT, default is welcome1", "welcome1"),
        ("| Password: required | Summer2024 |", "Summer2024"),
        ("API 키: 변경 완료 → ABC12345", "ABC12345"),
        ("비밀번호: `[비밀값]` Zx81kLmN2pQ9", "Zx81kLmN2pQ9"),
        ("비밀번호: 변경 완료\n- 운영: harbor2231", "harbor2231"),
        ("- 비밀번호: 서버별 목록\n- 운영 서버: harbor2231", "harbor2231"),
        ("비밀번호: 아래 계정으로 로그인해 주세요\nadmin:hanbit12", "hanbit12"),
        ("비밀번호:\nHanbit2024#", "Hanbit2024#"),
        ("비밀번호: 은하수별\n- 계정: admin", "은하수별"),
        ("- 비밀번호: 은하수별\n- 변경일: 2026-12-29", "은하수별"),
        ("비밀번호: 은하수별\n변경일은 내일입니다.", "은하수별"),
        ("비밀번호: 변경 완료 → harbor2231 서버부터 적용", "harbor2231"),
        ("비밀번호: 변경 완료 → moonstone81 참고 부탁드립니다", "moonstone81"),
        ("비밀번호: 변경 완료 → moonstone81 오류 없음", "moonstone81"),
        ("비밀번호: 변경 완료 → facade2024 서버 공통", "facade2024"),
        ("비밀번호: 재설정 완료 (topaz-3391 계정은 그대로)", "topaz-3391"),
        ("Password: deprecated → harbor2231 service only", "harbor2231"),
        ("비밀번호: 별도 공유 (new=harbor2231)", "harbor2231"),
        ("Password: not required, temp=harbor2231", "harbor2231"),
        ("비밀번호: 정책 변경 | new=harbor2231 |", "harbor2231"),
        ("비밀번호: 아래와 같습니다\n- 슬랙 채널: Falcon!8812", "Falcon!8812"),
        ("비밀번호: 아래와 같습니다\n- 빌드: Falcon!8812", "Falcon!8812"),
        ("비밀번호: 변경 내역\n- 본사: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 요청하신 목록입니다.\n- 본사: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("Password: here are the values\n- HQ: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 신규발급분\n- 운영: harbor2231", "harbor2231"),
        ("서버 목록 비밀번호: 아래와 같습니다\n- harbor2231", "harbor2231"),
        ("비밀번호: 계정 목록\n- admin: Xk29!aabQ7z", "Xk29!aabQ7z"),
        ("비밀번호: 계정 목록\n- ops_admin / PW: harbor2231", "harbor2231"),
        ("비밀번호: 계정 목록\n- ops_admin → harbor2231", "harbor2231"),
        ("비밀번호: 계정 목록\n- ops_admin 비번 harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 영업 부서: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 읽기 권한: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 배포 봇: harbor2231\n- 알림 봇: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참조\n- 임직원: harbor2231\n- 방문자: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참조\n• 운영자: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 변경 완료\n- 개발자: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("DB 비밀번호:\n- 권한: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 아래 참조\n- 본사: 21757196", "21757196"),
        ("비밀번호: 지정값\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 아래 관리자 계정 정보로 로그인하세요.\nharbor2231", "harbor2231"),
        ("비밀번호: 아래 표\n| 담당 | 초기값 |\n|--|--|\n| kim2024 | harbor2231 |", "harbor2231"),
        ("비밀번호: 변경 완료 → super-7731", "super-7731"),
        ("비밀번호: 변경 완료\n- 본사: Kp7mWq2xZt9b\n- 판교: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 바꿔 두었습니다.\n- 본사: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 바꿔 놨어요\n- 본사: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 교체 완료됨\n- 본사: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 재발급 (12월 30일)\n- 본사: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("Password: has been changed\n- HQ: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 공유합니다\n- DB 서버: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 재발급\n- 본사 → harbor2231\n- 판교: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        ("비밀번호: 변경 완료\n- 본사: [비밀값]\n- 판교: Rf4nHs8vLc3d", "Rf4nHs8vLc3d"),
        (f"API 키: 재발급\n- 검색: tvly-{'x7' * 12}\n- 지도: tm71LxQz90VbKc42", "tm71LxQz90VbKc42"),
        ("비밀번호: 변경 완료\n| 지점 | 비번 |\n|--|--|\n| 본사 | harbor2231 |", "harbor2231"),
        ("API 키: 교체\n| 용도 | 키 |\n|--|--|\n| 지도 | Rf4nHs8vLc3d |", "Rf4nHs8vLc3d"),
        ("비밀번호: 변경 완료\n- 운영: Rf4nHs8vLc3d\n- 개발: harbor2231", "harbor2231"),
        ("비밀번호: required (Topaz^2383)", "Topaz^2383"),
        ("비밀번호: 아래\nharbor2231", "harbor2231"),
        ("비밀번호: 초기값\nharbor2231", "harbor2231"),
        ("비밀번호: 하단 참조\n| 본사 | Zx81kLmN2pQ9 |", "Zx81kLmN2pQ9"),
        ("비밀번호: 매월 변경\n| 지점 | 값 |\n|--|--|\n| 본사 | Xk29!aabQ7z |", "Xk29!aabQ7z"),
        ("비밀번호: 아래 참조 | 본사: harbor2231 | 판교: ocean7742", "ocean7742"),
        ("비밀번호: 아래 참고 → 본사: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 (운영 서버: harbor2231)", "harbor2231"),
        ("아래 비밀번호: Falcon!8812 (본사)\n- 판교: Zx81kLmN2pQ9", "Zx81kLmN2pQ9"),
        ("- 계정: ops_admin\n- 비밀번호: 아래 참조\n- 운영: harbor2231", "harbor2231"),
        ("계정: ops_admin\n비밀번호: 아래 참조\n개발: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료\n- 운영 서버: harbor2231", "harbor2231"),
        ("비밀번호: 아래 표\n| 운영 | harbor2231 |\n|--|--|\n| 개발 | ocean7742 |", "harbor2231"),
        (
            "비밀번호: 아래\n| 지점 | 비고 | 비번 |\n|--|--|--|\n| A | Kp7mWq2xZt9b | harbor2231 |",
            "Kp7mWq2xZt9b",
        ),
        ("비밀번호: 아래 참조\n- 스위치: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 아래 참조\n- 사무실 PC: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 여수: 48291367", "48291367"),
        ("비밀번호: 각각 다름 (3개 지점)\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 각각 3개월마다 변경\n- 본사: harbor2231", "harbor2231"),
        (
            "- SSID: guest\n- 비밀번호: 아래 참조\n- postgres://ops:pw@db/app\n- 본사: harbor2231",
            "harbor2231",
        ),
        ("비밀번호: 사용자는 아래 비밀번호로 로그인하세요.\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 관리자 계정은 아래 표를 참고하세요.\n- 본사: harbor2231", "harbor2231"),
        ("비밀번호: 제품별로 다릅니다.\n- A제품: Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 아래 참조\n- 3층 대회의실 PC: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 (회의실PC: harbor2231)", "harbor2231"),
        ("비밀번호: 아래 참조\n- 발표 자료: harbor2231", "harbor2231"),
        ("비밀번호: 아래 참조\n- 강사: harbor2231", "harbor2231"),
        ("비밀번호: 서버 2대 각각 변경했고 이상 없습니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 관리자와 사용자 각각 1개씩 드립니다.\n- 관리자: harbor2231", "harbor2231"),
        (
            "비밀번호: 아래 참조\n- AWS_SECRET_ACCESS_KEY: 별도 전달\n- DB 관리자: harbor2231",
            "harbor2231",
        ),
        (
            "비밀번호: 지점별\n- GOOGLE_APPLICATION_CREDENTIALS=/etc/key.json\n- 본사: harbor2231",
            "harbor2231",
        ),
        ("비밀번호: 아래 참조\n- 본사: HQ2024-01", "HQ2024-01"),
        ("비밀번호: 8자 이상, 영문과 숫자 조합\n- 운영: harbor2231", "harbor2231"),
        ("비밀번호: 우리강산/문자", "우리강산/문자"),
        ("비밀번호: 8~16자, harbor2231", "harbor2231"),
        ("비밀번호: 특수문자(!@#$%)Kp7mWq2xZt9b", "Kp7mWq2xZt9b"),
        ("비밀번호: 바다+숫자77", "바다+숫자77"),
        ("파일 비밀번호: 아래 참고\n- 계약 문서: HANBIT2231!", "HANBIT2231!"),
        ("파일 비밀번호: 아래 참고\n- 견적 문서: QUOTE2024", "QUOTE2024"),
        ("비밀번호: 제품별로 다릅니다.\n- A제품: X7K9Q2M4P8", "X7K9Q2M4P8"),
        ("비밀번호: 제품별로 다릅니다.\n- A제품: AB1234-CD56EF-GH78", "AB1234-CD56EF-GH78"),
        ("와이파이 비밀번호: 아래 참고\n- 방문객: 71930482", "71930482"),
        ("비밀번호: 영문/숫자 조합\n- 운영: harbor2231", "harbor2231"),
        ("비밀번호: 영문+숫자 10자리\n- 임시: harbor2231", "harbor2231"),
        ("비밀번호: 대문자/소문자/숫자 포함\n- 운영: harbor2231", "harbor2231"),
        ("비밀번호: 영문·숫자 혼용\n- 운영: harbor2231", "harbor2231"),
        ("비밀번호: 정산과 영업 각각 1개 발급했습니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 각각 90일 이상 지나 변경했습니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 정산과 영업 각각 숫자 조합으로 발급함\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 정산과 영업에 각각 필요합니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 협력사에게 각각 필요합니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 국문/영문 각각 발급\n- 국문: harbor2231", "harbor2231"),
        ("비밀번호: 앞 네 자리 숫자는 각각 다릅니다.\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 담당자에게 문자 각각 발송\n- 정산: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 (대회의실: harbor2231)", "harbor2231"),
        ("비밀번호: 아래 참조\n- 본사: 미정\n- 회의실: harbor2231", "harbor2231"),
        ("비밀번호: 변경 완료 (자료: harbor2231)", "harbor2231"),
        ("비밀번호: 아래와 같습니다.\n- 신규 PC: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같습니다.\n- 지급 기기: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같습니다.\n- 1차 승인: harbor2231", "harbor2231"),
        ("비밀번호: 아래와 같습니다.\n- 스위치: harbor2231", "harbor2231"),
        (
            "비밀번호: 아래 참조\nAWS_SECRET_ACCESS_KEY: 별도 전달\nDB 관리자: harbor2231",
            "harbor2231",
        ),
    ],
)
def test_the_credential_itself_is_still_a_secret(
    text: str, secret: str, returned: Callable[[str], str]
) -> None:
    masked = mask_secret_spans(text)
    assert secret in text and secret not in masked
    assert any(f.entity == "SECRET" for f in detect(returned(text), ["common"]))
    assert mask_secret_spans(returned(text)) == returned(masked)
    assert mask_secret_spans(masked) == masked


@pytest.mark.parametrize("name", ["db-prod-01", "web01", "SW-CORE-01"])
@pytest.mark.parametrize("row", ["- {}: {}", "1. {}: {}", "• {}: {}", "| {} | {} |"])
def test_only_the_value_of_a_named_item_is_hidden(row: str, name: str) -> None:
    listed = "비밀번호: 서버별 목록\n" + row.format(name, "Xk29!aabQ7z")
    assert mask_secret_spans(listed) == listed.replace("Xk29!aabQ7z", "[비밀값]")


@pytest.mark.parametrize("gap", ["\n", "\n\n"])
@pytest.mark.parametrize("name", ["비밀번호", "비번", "PW", "초기값"])
def test_only_the_column_that_a_table_names_for_passwords_is_hidden(name: str, gap: str) -> None:
    table = f"비밀번호: 아래 표 참고{gap}| 지점 | 계정 | {name} | 담당 |\n|--|--|--|--|\n"
    table += "| 본사 | admin01 | {} | kim2024 |\n| 판교 | admin02 | {} | lee2023 |\n"
    masked = table.format("[비밀값]", "[비밀값]")
    assert mask_secret_spans(table.format("harbor2231", "ocean7742")) == masked


@pytest.mark.parametrize(
    "table",
    [
        "| 모델 | 커밋 | 담당 | 초기 |\n|--|--|--|--|\n| NT950XED | 9f3a1c7e5b2d | kim2024 | {} |",
        "| 서버 | 계정 | 초기 |\n|--|--|--|\n| web01 | ops_admin / {} | {} |",
        "| 구분 | 담당자 | 승인자 |\n|--|--|--|\n| 초기값 | {1} | {0} |",
        "| 서버 | 기존 비밀번호 | 신규 |\n|--|--|--|\n| 정산 | {0} | {0} |",
        "| 지점 | 관리자 | 사용자 |\n|--|--|--|\n| 본사 | {0} | {0} |",
        "| 지점 | 비밀번호 | 계정 | 방문객 |\n|--|--|--|--|\n| 본사 | {} | kim2024 | 1245103 |",
        "| 지점 | 납품 제품 | 비밀번호 |\n|--|--|--|\n| 본사 | NT950XED | {} |",
        "| 장비 | 시리얼 | 초기 비밀번호 |\n|--|--|--|\n| 공유기 | Rf4nHs8vLc3d | {} |",
        "| 항목 | 값 | 담당 |\n|--|--|--|\n| 초기 비밀번호 | {} | kim2024 |",
        "| 지점 | 관리자 | 일반 사용자 |\n|--|--|--|\n| 본사 | {} | {} |",
        "| 지점 | 관리자 | 운영자 |\n|--|--|--|\n| 본사 | {} | {} |",
        "| Device | Administrator | User |\n|--|--|--|\n| sw01 | {} | {} |",
        "| 서버 | 관리자 비밀번호 | 사용자 |\n|--|--|--|\n| 정산 | {} | {} |",
        "| 서버 | 관리자 | 사용자 | 비밀번호 |\n|--|--|--|--|\n| web01 | 김민준 | lee2023 | {} |",
        "| 이름 | 사번 | 초기 비밀번호 |\n|--|--|--|\n| 김민준 | h2024015 | {} |",
        "| 시스템 | 계정 | 비밀번호 |\n|--|--|--|\n| 정산 | db2admin | {} |",
        "| Server | User name | Password |\n|--|--|--|\n| web01 | B2B_ADMIN | {} |",
    ],
    ids=[
        "columns of other things",
        "an account and its password",
        "a row of values",
        "two passwords",
        "two roles",
        "beside a password",
        "a product and a password",
        "a serial number and a password",
        "a password that its row names",
        "a role with a longer name",
        "two roles that both run it",
        "roles in English",
        "a password beside a role",
        "a password and the names of two people",
        "an employee number and a password",
        "an account like a key and its password",
        "an account in capitals and its password",
    ],
)
def test_a_cell_is_read_with_the_head_of_its_column(table: str) -> None:
    text = f"비밀번호: 아래 표 참고\n{table}"
    masked = text.format("[비밀값]", "[비밀값]")
    assert mask_secret_spans(text.format("harbor2231", "Kp7mWq2xZt9b")) == masked
    assert mask_secret_spans(text.format("Kp7mWq2xZt9b", "harbor2231")) == masked


@pytest.mark.parametrize("head", ["와이파이", "비밀번호"])
@pytest.mark.parametrize("name", ["서버", "DB 계정"])
def test_a_word_like_a_key_is_hidden_in_a_column_of_names_too(name: str, head: str) -> None:
    text = f"비밀번호: 아래 표 참고\n| 지점 | {head} | {name} |\n|--|--|--|\n| 본사 | {{}} | {{}} |"
    masked = text.format("[비밀값]", "[비밀값]")
    assert mask_secret_spans(text.format("harbor2231", "Kp7mWq2xZt9b")) == masked
    assert mask_secret_spans(text.format("harbor2231", "web01")) == text.format("[비밀값]", "web01")


def test_a_word_like_a_key_is_hidden_when_no_column_is_named_for_passwords() -> None:
    text = "비밀번호: 아래 표 참고\n| 지점 | 와이파이 | DB 계정 |\n|--|--|--|\n| 본사 | {} | {} |"
    masked = mask_secret_spans(text.format("harbor2231", "RK7MZQ2LP9XW"))
    assert masked == text.format("[비밀값]", "[비밀값]")


@pytest.mark.parametrize("cell", ["admin / {}", "admin/{}", "ops({})"])
def test_a_word_like_a_key_beside_an_account_is_hidden(cell: str) -> None:
    head = "비밀번호: 아래 표 참고\n| 장비 | 계정 | root 비밀번호 |\n|--|--|--|\n| SW01 | "
    masked = mask_secret_spans(f"{head}{cell.format('k7m2x9qp')} | harbor2231 |")
    assert masked.startswith(head) and "k7m2x9qp" not in masked and "harbor2231" not in masked


@pytest.mark.parametrize("value", ["t2XgHnjdWS8D", "harbor2231"])
@pytest.mark.parametrize(
    "empty",
    ["", "-", "별도 문의", "https://wiki.example.com/wifi", "postgres://ops:pw@db.local/app"],
)
@pytest.mark.parametrize("row", ["- {}: {}", "1. {}: {}", "| {} | {} |", "- {} → {}", "- {} ({})"])
@pytest.mark.parametrize("head", ["비밀번호:", "비밀번호: 아래 참조", "Password: see below"])
def test_a_list_goes_on_past_an_item_without_a_value(
    head: str, row: str, empty: str, value: str
) -> None:
    items = [("본사", empty), ("판교", value), ("부산", empty), ("대구", value)]
    masked = mask_secret_spans("\n".join([head, *(row.format(*item) for item in items)]))
    assert value not in masked and "대구" in masked
    assert mask_secret_spans(masked) == masked


@pytest.mark.parametrize("heading", ["[판교]", "■ 판교", "**판교**", "# 판교", "판교"])
@pytest.mark.parametrize("gap", ["\n", "\n\n"])
def test_a_list_that_its_label_points_at_goes_on_below_the_next_heading(
    gap: str, heading: str
) -> None:
    listed = f"비밀번호: 아래 참조\n[본사]\n- 3층: {{}}{gap}{heading}\n- 2층: {{}}\n"
    masked = listed.format("[비밀값]", "[비밀값]")
    assert mask_secret_spans(listed.format("harbor2231", "ocean7742")) == masked


@pytest.mark.parametrize(
    "after",
    [
        "\n[담당자]\n- 영업: kim2024",
        "\n확인해 주세요\n- 영업: kim2024",
        "\n문의는 IT팀으로 주세요.\n영업: kim2024",
        "| 계정 | kim2024 |",
        "- 서버: web2024",
        "- 접속 서버: web2024",
        "- 역할: admin24",
        "- Role: admin24",
        "- 단축키: Space+F12",
        "- 잠금: Super+F12",
    ],
)
def test_what_follows_a_list_of_passwords_is_shown(after: str) -> None:
    listed = f"비밀번호: 아래 참조\n- 본사: {{}}\n{after}\n"
    assert mask_secret_spans(listed.format("harbor2231")) == listed.format("[비밀값]")


@pytest.mark.parametrize(
    "text",
    [
        "비밀번호:\n- 본사: harbor2231\n",
        "비밀번호: 아래\n- 본사: harbor2231\n- 판교: ocean7742\n",
        "비밀번호: 전체 목록\n\n- 본사: harbor2231\n- 판교: ocean7742\n",
        "비밀번호: 변경 완료\n- 운영: harbor2231\n",
        "비밀번호: harbor2231 (지점은 아래)\n- 판교: ocean7742\n",
        "비밀번호: 아래 참조\n```\n[본사]\n- 3층: harbor2231\n\n[판교]\n- 2층: ocean7742\n```\n",
        "비밀번호: 분기마다 변경\n- 담당: kim2024\n",
    ],
)
def test_a_text_reads_the_same_whichever_way_its_lines_end(text: str) -> None:
    masked = mask_secret_spans(text)
    assert mask_secret_spans(text.replace("\n", "\r\n")) == masked.replace("\n", "\r\n")


def test_a_list_below_a_password_and_the_news_of_it_is_about_something_else() -> None:
    below = "변경 완료\n- 구성: Rf4nHs8vLc3d"
    assert mask_secret_spans(f"비밀번호: harbor2231, {below}") == f"비밀번호: [비밀값], {below}"


def test_what_a_hidden_value_spells_says_nothing_of_the_list_below() -> None:
    masked = "비밀번호: [비밀값]\n- DB: R9TX30ABCDE"
    assert mask_secret_spans(masked.replace("[비밀값]", "은하수별2024")) == masked
    assert mask_secret_spans(masked) == masked


@pytest.mark.parametrize("fence", ["", "```text\n"], ids=["list", "fenced"])
@pytest.mark.parametrize(
    "head",
    [
        "비밀번호: 지점별",
        "비밀번호: (서버별)",
        "비밀번호: 고객사별로",
        "API 키: 서비스별:",
        "Password: below",
        "Password: see below.",
        "Password: as follows:",
        "Password: (per site)",
        "Password: the following",
        "비밀번호: 아래",
        "비밀번호: 아래 참조",
        "지점별 비밀번호: 아래 참조",
        "비밀번호: 아래를 참고하세요",
        "비밀번호: 하단 참조",
        "비밀번호: 맨아래 참고",
        "비밀번호: 지점마다 다름",
        "비밀번호: 각각 다름",
        "비밀번호: 표 참조",
        "비밀번호: 목록 참고",
        "비밀번호: 리스트를 참조",
        "비밀번호: 점포별",
        "비밀번호: 지점별 부여",
        "비밀번호: 리스트",
        "비밀번호: 초기값",
    ],
)
def test_a_line_that_only_heads_a_list_is_shown_and_the_list_is_hidden(
    head: str, fence: str
) -> None:
    listed = f"{head}\n{fence}- 본사: {{}}\n- 판교: {{}}\n"
    masked = listed.format("[비밀값]", "[비밀값]")
    assert mask_secret_spans(listed.format("t2XgHnjdWS8D", "k2SRVg7wME7L")) == masked
    assert mask_secret_spans(listed.format("Xk29!aabQ7z", "Kp83!zzwR4t")) == masked
    assert mask_secret_spans(masked) == masked


@pytest.mark.parametrize(
    ("prefix", "length"),
    [
        ("sk-proj-", 32),
        ("sk_live_", 32),
        ("ghp_", 36),
        ("gho_", 36),
        ("glpat-", 20),
        ("xoxb-", 32),
        ("ya29.", 32),
        ("tvly-", 32),
        ("AIza", 35),
        ("AKIA", 16),
        ("123456789:", 35),
    ],
)
def test_a_list_goes_on_past_the_key_of_a_service(prefix: str, length: int) -> None:
    listed = "API 키:\n- 메일 - {}\n- 지도 - {}"
    key = prefix + hashlib.shake_256(prefix.encode()).hexdigest(18)[:length].upper()
    masked = mask_secret_spans(listed.format(key, "Rk7!mZq2Lp"))
    assert masked == listed.format("[비밀값]", "[비밀값]")


@pytest.mark.parametrize("state", ["변경 완료", "없음"])
@pytest.mark.parametrize(
    "name",
    [
        "담당",
        "담당자명",
        "문의",
        "연락처",
        "작성자",
        "계정",
        "아이디",
        "부서",
        "소속",
        "사번",
        "서버 이름",
        "호스트",
        "기기",
        "장비",
        "기종",
        "모델",
        "티켓 번호",
        "Owner",
        "username",
        "account",
        "hostname",
        "server",
        "model",
        "ticket",
        "requested by",
    ],
)
def test_another_thing_on_the_line_of_a_password_is_no_password(name: str, state: str) -> None:
    line = f"비밀번호: {state} | {name}: kim2024"
    assert mask_secret_spans(line) == line


@pytest.mark.parametrize("place", ["VPN", "DB", "admin"])
@pytest.mark.parametrize(
    "line", ["비밀번호: 변경 완료 | {}={}", "비밀번호: 없음 ({}={})", "Password: see wiki; {}={}"]
)
def test_a_password_named_for_its_place_is_hidden(line: str, place: str) -> None:
    assert "harbor2231" not in mask_secret_spans(line.format(place, "harbor2231"))


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        (
            '{"body": "id: app\\npassword: Xk29aabQ7z\\nmode',
            '{"body": "id: app\\npassword: [비밀값]\\nmode',
        ),
        (
            '{"body": "{\\"password\\": \\"Xk29aabQ7z\\"}"}',
            '{"body": "{\\"password\\": \\"[비밀값]\\"}"}',
        ),
        ('{"password": "Xk29\\"aabQ7z"}', '{"password": "[비밀값]"}'),
        ('{"password": "Xk29aabQ7z\\\\"}', '{"password": "[비밀값]"}'),
        ('{"password": "Xk29:aab=Q7z"}', '{"password": "[비밀값]"}'),
        (
            '{"\\ube44\\ubc00\\ubc88\\ud638": "Xk29aabQ7z"}',
            '{"\\ube44\\ubc00\\ubc88\\ud638": "[비밀값]"}',
        ),
        ('{"db:password": "Xk29aabQ7z"}', '{"db:password": "[비밀값]"}'),
        ('{"비밀번호:": "Xk29aabQ7z"}', '{"비밀번호:": "[비밀값]"}'),
        (
            '{"hint": "password: \'", "password": "Xk29aabQ7z\'"}',
            '{"hint": "password: \'", "password": "[비밀값]"}',
        ),
        (
            '{"url": "postgres:\\/\\/app:Xk29aabQ7z@db.example.com"}',
            '{"url": "[비밀값]db.example.com"}',
        ),
        (
            '{"password": 84720193, "memo": "API 키: 관리자 콘솔에서 발급합니다"}',
            '{"password": [비밀값], "memo": "API 키: 관리자 콘솔에서 발급합니다"}',
        ),
        ('{"password": [비밀값], "body": "비밀번호: \\n끝"}', None),
        (
            '{"label": "비밀번호:", "value": 84720193}',
            '{"label": "비밀번호:", "value": [비밀값]}',
        ),
        (
            '{"label": "비밀번호:", "value": "hanul-tree"}',
            '{"label": "비밀번호:", "value": "[비밀값]"}',
        ),
        ('["비밀번호:", "Xk29\\"aabQ7z"]', '["비밀번호:", "[비밀값]"]'),
        ('["비밀번호:", "", "hanul-tree"]', '["비밀번호:", "", "[비밀값]"]'),
        ('{"body": "1. id: string\\n2. password: string\\n3. name: string', None),
        (
            '{"password": [\n  "Xk29aabQ7z"\n], "page": 1}',
            '{"password": [\n  "[비밀값]"\n], "page": 1}',
        ),
        (
            '{"a": "비밀번호: 필수\\npostgres://app:Xk29aabQ7z@db.example.com"}\n{"b": 1}',
            '{"a": "비밀번호: 필수\\n[비밀값]db.example.com"}\n{"b": 1}',
        ),
        ("password: Xk29\\nQ7z!aab 입니다", "password: [비밀값] 입니다"),
        ("비밀번호: `it's9!Qz` 입니다", "비밀번호: `[비밀값]` 입니다"),
        ('const password =\n  "Harbor2231";', 'const password =\n  "[비밀값]";'),
        ('logger.info("password: %s\\n", name)', None),
        ('print("비밀번호: 8자 이상\\n다시 입력하세요\\n")', None),
        ('{"password": "At least 8 characters.\\nInclude a number."}', None),
        ('\n[{"body": "비밀번호: 영문과 숫자를 섞어 12자 이상으로 정해 주세요."}]', None),
        ("C:\\new\\temp\\readme.txt 파일을 여세요", None),
        (
            '[{"cell": [{"text": "비밀번호:"}]}, {"cell": [{"text": "hanbit-2247"}]}]',
            '[{"cell": [{"text": "비밀번호:"}]}, {"cell": [{"text": "[비밀값]"}]}]',
        ),
        (
            '[{"text": {"content": "비밀번호: "}, "plain_text": "비밀번호: "},'
            ' {"text": {"content": "hanbit-2247"}, "plain_text": "hanbit-2247"}]',
            '[{"text": {"content": "비밀번호: "}, "plain_text": "비밀번호: "},'
            ' {"text": {"content": "[비밀값]"}, "plain_text": "[비밀값]"}]',
        ),
        ('HTTP 200 OK\n{"body": "비밀번호:\\nSHA-256과 salt(16bytes)로 해시합니다."}', None),
        ('HTTP 200 OK\n{"body": "PASSWORD=\\nWORKERS=4"}', None),
        (
            '{"body": "비밀번호: 아래 참고\\nharbor2231',
            '{"body": "비밀번호: 아래 참고\\n[비밀값]',
        ),
        (
            'reply="비밀번호: 아래 참고\\n- 본사: harbor2231\\n- 판교: ocean7742"',
            'reply="비밀번호: 아래 참고\\n- 본사: [비밀값]\\n- 판교: [비밀값]"',
        ),
        (
            'reply="비밀번호: 아래 참고\\n1. 본사: harbor2231\\n2. 판교: ocean7742"',
            'reply="비밀번호: 아래 참고\\n1. 본사: [비밀값]\\n2. 판교: [비밀값]"',
        ),
        (
            'printf "Password: temp %s\\n" Summer24',
            'printf "Password: [비밀값] %s\\n" [비밀값]',
        ),
        (
            '{"body": "비밀번호: harbor2231\\n1. 로그인\\n2. 변경\\n끝',
            '{"body": "비밀번호: [비밀값]\\n1. 로그인\\n2. 변경\\n끝',
        ),
        (
            '```json\n{"body": "password: str = \\"harbor2231\\"\\nmode: a"}\n```',
            '```json\n{"body": "password: str = \\"[비밀값]\\"\\nmode: a"}\n```',
        ),
        ("password: ab\\new7!Qz, see C:\\temp", "password: [비밀값], see C:\\temp"),
        (
            '{"body": "API 키: 서비스별 정리\\n1. 서버: web01\\n2. 메일: Kp7mWq2xZt9b',
            '{"body": "API 키: 서비스별 정리\\n1. 서버: web01\\n2. 메일: [비밀값]',
        ),
        (
            "비밀번호: 정산 S2t4l\\b5ERwy, 영업 DUqXY\\tyOHy2, 인사 Kp7mWq2xZt9b",
            "비밀번호: [비밀값] [비밀값], 영업 [비밀값], 인사 [비밀값]",
        ),
        (
            "비밀번호: 아래\\n1. 본사: kRwqLmpz\\n2. 판교: hsE8JNpj\\n3. 부산: Sky!Blue\\n4. 끝",
            "비밀번호: 아래\\n1. 본사: [비밀값] 판교: [비밀값]\\n3. 부산: [비밀값] 끝",
        ),
        (
            "비밀번호: 아래 참조\\n- 본사: sunny\\nday7\\n- 판교: hsE8JNpj",
            "비밀번호: 아래 참조\\n- 본사: [비밀값] 판교: [비밀값]",
        ),
        (
            "비밀번호: 아래와 같이 변경\n- CORP\\nkim / Summer24\n- CORP\\tlee / ocean7742",
            "비밀번호: 아래와 같이 변경\n- CORP\\nkim / [비밀값]\n- CORP\\tlee / [비밀값]",
        ),
        (
            '{"msg": "비밀번호: 변경 완료\\n- 본사: Rf4nHs8vLc3d"}\n{"msg": "배포 시작"}',
            '{"msg": "비밀번호: 변경 완료\\n- 본사: [비밀값]"}\n{"msg": "배포 시작"}',
        ),
        (
            "비밀번호: 변경 완료\n- 본사: Rf4nHs8vLc3d\n- 영업: kim2024",
            "비밀번호: 변경 완료\n- 본사: [비밀값]\n- 영업: kim2024",
        ),
        (
            "reply=비밀번호: 아래 참고\\n본사 harbor9793\\n판교 River@2399",
            "reply=비밀번호: 아래 참고\\n본사 [비밀값] [비밀값]",
        ),
        (
            "reply=비밀번호: 아래 참고\\n1호기 - lh7H2Emo\\n2호기 - vk68r3OfgNmgQozC",
            "reply=비밀번호: 아래 참고\\n1호기 - [비밀값] - [비밀값]",
        ),
        (
            "reply=비밀번호: 아래 참고\\n1. 본사: MIVBYvoied\\n2. 판교: River@2399",
            "reply=비밀번호: 아래 참고\\n1. 본사: [비밀값] 판교: [비밀값]",
        ),
        (
            "reply=비밀번호: 아래 참고\\n계획 plan2026\\n판교 River@2399",
            "reply=비밀번호: 아래 참고\\n계획 plan2026\\n판교 [비밀값]",
        ),
        (
            "reply=비밀번호: 아래 참고\\n장비 cat9300\\n판교 River@2399",
            "reply=비밀번호: 아래 참고\\n장비 cat9300\\n판교 [비밀값]",
        ),
        (
            "reply=비밀번호: 아래 참고\\n서버 ldap01\\n판교 River@2399",
            "reply=비밀번호: 아래 참고\\n서버 ldap01\\n판교 [비밀값]",
        ),
    ],
    ids=[
        "cut short",
        "JSON inside",
        "quote in a value",
        "backslash at the end of a value",
        "colon in a value",
        "escaped name",
        "colon in a name",
        "colon at the end of a name",
        "quote in a hint",
        "escaped slashes",
        "number",
        "number hidden before",
        "number beside its label",
        "words beside their label",
        "quote in a value beside its label",
        "words after an empty text",
        "list of fields cut short",
        "list",
        "one JSON a line",
        "backslash in a value",
        "quote in code",
        "code on the next line",
        "format string",
        "Korean rule in code",
        "rule of two lines",
        "list of pages",
        "Windows path",
        "next cell of a table",
        "text given twice",
        "line after a label",
        "setting after an empty one",
        "value below its label cut short",
        "list in a log",
        "numbered list in a log",
        "value after the text that names it",
        "steps after a value",
        "quote after a value",
        "backslashes in a value and beside it",
        "server before a value",
        "backslashes in two of three values",
        "values without a digit",
        "backslash in a value of a list",
        "accounts of a domain",
        "value at the end of a line of JSON",
        "account after a random value",
        "a word and a number before a value",
        "letters around a digit before a value",
        "capitals before a value",
        "year before a value",
        "model before a value",
        "host before a value",
    ],
)
def test_an_escape_neither_hides_a_secret_nor_makes_one(text: str, masked: str | None) -> None:
    assert mask_secret_spans(text) == (masked or text)
    assert mask_secret_spans(masked or text) == (masked or text)


@pytest.mark.parametrize("layers", range(1, 5))
def test_json_is_judged_alike_however_often_it_is_wrapped(layers: int) -> None:
    def wrapped(text: str) -> str:
        for _ in range(layers):
            text = json.dumps({"body": text})
        return text

    rule = "가입 안내\n비밀번호: 8자 이상, 영문과 숫자를 함께 써 주세요.\n끝"
    assert mask_secret_spans(wrapped(rule)) == wrapped(rule)
    given = wrapped("접속 안내\npassword: Xk29aabQ7z\n끝")
    assert mask_secret_spans(given) == given.replace("Xk29aabQ7z", "[비밀값]")


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ('{"label": "비밀번호:", "value": "Xk29aabQ7z"}', True),
        ('{"label": "비밀번호:", "input": {"type": "password", "value": "Xk29aabQ7z"}}', True),
        ('[["아이디:", "root"], ["비밀번호:", "Xk29aabQ7z"]]', True),
        ('[{"text": "비밀번호:"}, {"text": "Xk29aabQ7z"}]', True),
        ("[('아이디:', 'root'), ('비밀번호:', 'Xk29aabQ7z')]", True),
        (
            '[{"type": "text", "text": "비밀번호:"}, {"type": "text", "text": "Xk29aabQ7z"}]',
            True,
        ),
        (
            '{"elements": [{"type": "text", "text": "API key: ", "style": {"bold": true}},'
            ' {"type": "text", "text": "Xk29aabQ7z"}]}',
            True,
        ),
        (
            '{"rich_text": [{"type": "text", "text": {"content": "비밀번호: "}},'
            ' {"type": "text", "text": {"content": "Xk29aabQ7z"}}]}',
            True,
        ),
        (
            '[{"content": "비밀번호: ", "textStyle": {"bold": true}},'
            ' {"content": "Xk29aabQ7z\\n", "textStyle": {}}]',
            True,
        ),
        (
            '{"type": "tableRow", "content": [{"type": "tableCell", "content": [{"type":'
            ' "paragraph", "content": [{"type": "text", "text": "비밀번호:"}]}]},'
            ' {"type": "tableCell", "content": [{"type": "paragraph", "content":'
            ' [{"type": "text", "text": "Xk29aabQ7z"}]}]}]}',
            True,
        ),
        ('[{"tag": "dt", "text": "비밀번호:"}, {"tag": "dd", "text": "Xk29aabQ7z"}]', True),
        ('[{"text": "비밀번호:"}, {"text": "Xk29aabQ7z 로 바꿨습니다."}]', True),
        (
            '[{"text": {"content": "비밀번호: "}, "plain_text": "비밀번호: "},'
            ' {"text": {"content": "Xk29aabQ7z"}, "plain_text": "Xk29aabQ7z"}]',
            True,
        ),
        ('[{"text": "비밀번호:"}, {"text": "영문과 숫자를 섞어 8자 이상"}]', False),
        ('[{"name": "Password:"}, {"name": ""}, {"name": "Sign in"}]', False),
        ('["비밀번호:", "아이디:", "3f9a1c2"]', False),
        ('["비밀번호:", "필수", "harbor-19"]', False),
        (
            '{\n  "label": "비밀번호:",\n  "help": "8자 이상",\n  "testId": "login-pw-3f8a2c"\n}',
            False,
        ),
        ('[["비밀번호:", "8자 이상"], ["참고:", "PROJ-1234"]]', False),
        ('[{"label": "비밀번호:", "id": "input-12"}, {"id": "a8f3c2e1b"}]', False),
    ],
)
@pytest.mark.parametrize("around", ["{}", "HTTP 200 OK\n\n{}", "```json\n{}\n```", "{0}\n{0}"])
def test_a_label_and_its_value_may_be_strings_of_their_own(
    text: str, hidden: bool, around: str
) -> None:
    given = around.format(text)
    masked = given.replace("Xk29aabQ7z", "[비밀값]")
    assert (masked != given) is hidden and mask_secret_spans(given) == masked


@pytest.mark.parametrize(
    "text",
    [
        "password: use moonlight for now",
        "password: change it to moonlight",
        "password: it is moonlight",
        "password: was moonlight before",
        "password: set to moonlight for now",
        "password: the one from last time, moonlight",
        "password: same as before (moonlight)",
    ],
)
def test_a_sentence_that_tells_the_password_is_not_a_description(text: str) -> None:
    assert any(f.entity == "SECRET" for f in detect(text, ["common"]))


@AS_RETURNED
@pytest.mark.parametrize(
    "text",
    [
        "비밀번호: 별도 공유\nmysql --password={}",
        "비밀번호: 별도 공유\ndocker run -e DB_PASSWORD={} app",
        "비밀번호: 아래와 같이 설정 → DB_PASSWORD={}",
        "비밀번호: Harbor!2231 / DB_PASSWORD={} 로 변경",
        "비밀번호:\nPASSWORD={}",
    ],
)
def test_the_name_a_setting_gives_its_value_is_left_readable(
    text: str, returned: Callable[[str], str]
) -> None:
    masked = text.format("[비밀값]").replace("Harbor!2231", "[비밀값]")
    assert mask_secret_spans(returned(text.format("harbor2231"))) == returned(masked)


@AS_RETURNED
@pytest.mark.parametrize(
    "before", ["비밀번호: 임시 ", "password = 어제 ", "API 키: 새 값 ", "비밀번호: Harbor!2231 → "]
)
@pytest.mark.parametrize(
    "value",
    [
        "GRANITE-9629",
        "COPPE22233",
        "password5",
        "lantern1.3",
        "maple79.io",
        "2023-copper",
        "granite:9777",
        "river=3927",
        "aBcdef/gHijkl/mNop12",
        "^[kNx5MYjC",
        "app://reset/maple79",
    ],
)
def test_no_word_that_may_be_the_value_is_left_on_a_line_that_is_hidden_in_part(
    before: str, value: str, returned: Callable[[str], str]
) -> None:
    text = f"{before}{value} 로 변경\n끝"
    masked = mask_secret_spans(text)
    assert value not in masked and masked.endswith("변경\n끝")
    assert mask_secret_spans(returned(text)) == returned(masked)


@pytest.mark.parametrize("label", ["AWS_SECRET_ACCESS_KEY=", "password="])
def test_a_key_is_hidden_whole_wherever_the_value_before_it_stops_being_read(label: str) -> None:
    key = hashlib.shake_256(b"fictional").hexdigest(20)
    for length in range(200, 330):
        text = f"비밀번호: hunter2 {('설명 ' * 120)[:length]} {label}{key} 끝"
        assert key[-10:] not in mask_secret_spans(text), length


def test_a_key_where_a_long_line_stops_being_read_is_never_hidden_in_part() -> None:
    key = hashlib.shake_256(b"fictional").hexdigest(20)
    for length in range(200, 330):
        masked = mask_secret_spans(f"비밀번호: hunter2 {('설명 ' * 120)[:length]} {key} 끝")
        assert (key[:8] in masked) == (key[-8:] in masked), length


def test_a_long_paragraph_about_a_password_is_not_a_secret_wherever_it_is_cut() -> None:
    rule = "영문과 숫자를 섞어 주시고 자리를 비울 때는 화면을 잠가 주세요 "
    for length in range(1, 40):
        text = f"비밀번호: 사내 규정에 따라 {'아' * length}주 길게 정하고 {rule * 9}"
        assert mask_secret_spans(text) == text, length


@pytest.mark.parametrize(
    ("head", "part", "count", "tail"),
    [
        ("password: x", " ", 5_000, "가"),
        ("password: x", "\t", 5_000, "가"),
        ("비밀번호: 아래", " ", 5_000, ""),
        ("비밀번호: 목록", "\t", 5_000, "가"),
        ("비밀번호: 아래 참조\n- 본사", " ", 5_000, "가"),
        ("비밀번호: 아래 참조\n본사", " ", 100, "가"),
        ("비밀번호: 아래 참조\n| 지점 |\n|", "-", 5_000, "x"),
        ("비밀번호: 아래 참조\n", "- 본사: 별도 문의\n", 500, ""),
        ("", "비밀번호: 아래 참조\n- 본사: 별도 문의\n", 250, ""),
        ("", "- AWS_SECRET_ACCESS_KEY: 아래 참조\n- 본사: 별도 문의\n", 40, ""),
        ("비밀번호: 아래\n| 지점 | ", "a", 2_500, f" |\n|--|--|\n{'| 본사 | kim2024 |\n' * 100}"),
        ("비밀번호: 아래 표\n|", " 지점 |", 2_000, f"\n|--|\n{f'|{" kim2024 |" * 30}\n' * 40}"),
        ('"password": "비밀번호를 ', "가", 5_000, ' 합니다"'),
        ('"password": "비밀번호를 ', "a1", 2_500, ' 합니다"'),
        ('"password": "키 ', "가", 5_000, ' 합니다"'),
        ("f(password: x", " or a", 1_000, " 가"),
        ('"password": "비밀번호', ",", 5_000, 'x"'),
        ('"password": "비밀번호', "…", 5_000, 'x"'),
        ("", "\\", 5_000, "password: x"),
        ("비밀번호: harbor2231 \\n abc1", "\\", 20_000, ""),
        ('"', '\\"a ', 2_500, ""),
        ("", "[", 5_000, "\\n"),
        ('["', '비밀번호: 8자 이상\\n", "', 250, '"]'),
        ('["', 'password=", "', 1_000, '"]'),
        ('["', 'password:", "", "', 1_000, '"]'),
        ("password", " ", 5_000, "x"),
        ("비밀번호: 설명합니다 → a1", ".", 5_000, "가x"),
        ("비밀번호: 설명합니다 → a1", ")", 5_000, "가x"),
        ("", "비밀번호: 설명합니다 → ", 1_000, ""),
        ("비밀번호:\n", "*", 5_000, " x"),
        ("비밀번호:\nabc1ef", "`", 5_000, "x y"),
        ("비밀번호: 변경 완료 → ", "db-", 1_750, "1x"),
        ("", "| 비밀번호: | 값 ", 375, ""),
        ("", "password = x = ", 375, ""),
        ("", "password: a, b, c, ", 300, ""),
        ("", "비밀번호: 변경 (web-prod-01) ", 250, ""),
        ("", "비밀번호:\n- a1b2c3 ", 375, ""),
        ("비밀번호: ", "별", 72, "x"),
        ("비밀번호: ", " ", 5_000, ""),
        ("비밀번호:\n", "\t", 5_000, "x"),
        ("비밀번호: 변경 완료 (", "분기별", 22, " x"),
        ("비밀번호: ", "분기별로 다름 ", 6, "x"),
        ("비밀번호: 8자 이상, ", "영문/숫자+", 14, "x"),
        ("비밀번호: 변경 완료 → a", "1", 5_000, " 서버"),
        ("비밀번호: 변경 완료 → ", "a1", 2_500, " 서버"),
        ("", "비밀번호: 변경 " * 30 + "\n" + "- 서버: web-prod-01\n" * 199, 1, ""),
    ],
    ids=[
        "spaces",
        "tabs",
        "spaces after a heading",
        "tabs after a heading",
        "spaces after an item",
        "spaces after a name",
        "hyphens below the head of a table",
        "items without a value",
        "headings of one item",
        "settings of one item",
        "a table of a long head",
        "a table of many columns",
        "korean",
        "ascii",
        "after a noun",
        "alternatives",
        "commas",
        "dots",
        "backslashes",
        "backslashes after a value",
        "escaped quotes",
        "open brackets",
        "JSON strings",
        "labels in a list",
        "labels without a value",
        "spaces after a label's name",
        "dots after a value",
        "brackets after a value",
        "labels after arrows",
        "asterisks below a label",
        "backticks below a label",
        "hyphens in a name",
        "labels in a row of a table",
        "labels between equals signs",
        "labels before short words",
        "labels before names",
        "labels at the end of listed values",
        "one syllable",
        "spaces after a label",
        "tabs below a label",
        "one word",
        "one note",
        "one rule",
        "one number",
        "letters and digits",
        "labels above a list",
    ],
)
def test_judging_a_value_stays_linear_on_a_long_line(
    head: str, part: str, count: int, tail: str
) -> None:
    def seconds(times: int) -> float:
        started = time.process_time()
        mask_secret_spans(head + part * (count * times) + tail)
        return time.process_time() - started

    assert any(seconds(4) < 8 * max(seconds(1), 0.02) for _ in range(3))


async def _default(db: AsyncSession) -> RuleSet:
    from tests.authz.d04_support import seed_scope

    await seed_scope(db)
    rules = await resolve(db, TEST_TENANT_ID, None, "standard")
    assert rules is not None and rules.template == "builtin:kr-minimum"
    return rules


@pytest.mark.parametrize(
    ("line", "withheld"),
    [
        ("비밀번호: 8자 이상, 영문과 숫자를 함께 써 주세요.", False),
        ("비밀번호: Xk29aabQ7z", True),
    ],
)
async def test_the_model_reads_a_page_that_explains_a_password_but_not_one_that_gives_it(
    db: AsyncSession, line: str, withheld: bool
) -> None:
    @tool
    def open_page(url: str) -> str:
        """Open a synthetic page."""
        return json.dumps(
            {"http_status": 200, "body": f"가입 안내\n{line}\n끝"}, ensure_ascii=False
        )

    call = {"name": "open_page", "args": {"url": "/join"}, "id": "page", "type": "tool_call"}
    model = _model(AIMessage(content="", tool_calls=[call]), AIMessage(content="읽었습니다."))
    await _run(model, "가입 안내를 읽어 줘", rules=await _default(db), tools=[open_page])
    [result] = [m for m in model.seen[-1] if isinstance(m, ToolMessage)]
    assert (line not in str(result.content)) is withheld


async def test_the_default_policy_leaves_code_in_the_question_tool_result_and_answer(
    db: AsyncSession,
) -> None:
    document = "| 이름 | 형식 |\npassword: string (필수)"

    @tool
    def read_document(name: str) -> str:
        """Read a synthetic document."""
        return document

    model = _model(
        AIMessage(
            content="",
            tool_calls=[
                {"name": "read_document", "args": {"name": "api"}, "id": "doc", "type": "tool_call"}
            ],
        ),
        AIMessage(content=CODE),
    )
    question = f"아래 코드에 주석을 달아 줘.\n{LOGIN}"
    agent, config, _ = await _run(model, question, rules=await _default(db), tools=[read_document])
    assert question in str(model.seen[0]) or LOGIN in str(model.seen[0])
    messages = await _stored(agent, config)
    assert [m.content for m in messages if isinstance(m, ToolMessage)] == [document]
    assert messages[-1].content == CODE


async def _shown(
    text: str, seed: int, stage: Stage = "output", rules: RuleSet = BUILTIN_TEMPLATES["kr-minimum"]
) -> str:
    from app.guardrails.middleware import Guard, _StreamGuard

    redactor = StreamRedactor(_StreamGuard(Guard(rules, None)))
    shown, position = "", 0
    while position < len(text):
        size = 1 + (position * 7 + seed) % 12
        shown += await redactor.feed(("answer", 0), text[position : position + size], stage)
        position += size
    return shown


async def _in_pieces(pieces: Sequence[str], rules: RuleSet) -> str:
    from app.guardrails.middleware import Guard, _StreamGuard

    redactor = StreamRedactor(_StreamGuard(Guard(rules, None)))
    return "".join([await redactor.feed(("answer", 0), piece, "output") for piece in pieces])


@pytest.mark.parametrize("seed", range(20))
async def test_streamed_code_is_shown_as_written_and_a_streamed_secret_never_is(seed: int) -> None:
    answer = CODE + "끝.\n" * 90
    code = await _shown(answer, seed)
    assert LOGIN in code and answer.startswith(code)
    for written, parts in (
        ("password: hunter2", ("hunter", "ter2")),
        ("AWS_SECRET_ACCESS_KEY=" + "wJalrXUtnFEMI/fictional0042", ("wJalr", "fictional")),
        ("https://example.com/?key=YOUR_API_KEY_zq81fictional0042", ("zq81", "0042")),
        ("sk-hancom-llm-gateway-production", ("hancom", "production")),
        ("비밀번호: 아래와 같이 변경 → Harbor!2231", ("Harbor", "2231")),
    ):
        secret = await _shown("설명입니다. " * (16 + seed) + written + "\n" + "끝. " * 90, seed)
        assert "[비밀값]" in secret and not any(part in secret for part in parts)


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize(
    ("before", "length", "after"),
    [
        ("sk-proj-", 156, "\n"),
        ("sk-proj-", 156, "입니다. "),
        ("https://example.com/files?token=", 200, " "),
        ("https://example.com/files?token=", 1400, "&page=2 "),
        ('api_key = "', 300, '"\n'),
        ('{"next":"https://example.com/files?token=', 900, '","page":2}\n'),
    ],
)
async def test_no_part_of_a_long_key_is_streamed(
    seed: int, before: str, length: int, after: str
) -> None:
    key = hashlib.shake_256(b"fictional").hexdigest(length // 2)
    shown = await _shown(
        "설명입니다. " * (16 + seed)
        + "가" * (seed % 7)
        + " "
        + before
        + key
        + after
        + "끝. " * 200,
        seed,
    )
    assert "[비밀값]" in shown and "끝. 끝." in shown
    assert not any(key[at : at + 8] in shown for at in range(length - 7))


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize(
    ("before", "length", "after"),
    [
        ('{"password": "', 520, '"}\n'),
        ('{"password": "', 900, '"}\n'),
        ('API_KEY="', 640, '"\n'),
        ("API 키: hunter2 " + "설명을 적습니다 " * 30, 240, " 입니다.\n"),
        ("API 키: hunter2 " + "설명을 적습니다 " * 30, 400, " 입니다.\n"),
        ('{"label": "API 키:", "value": "', 940, '"}\n'),
        ('[{"type": "text", "text": "API 키: "}, {"type": "text", "text": "', 940, '"}]\n'),
        ("DATABASE_URL=postgresql://app:", 940, "@db.example.com/app\n"),
    ],
    ids=[
        "JSON",
        "longer JSON",
        "setting",
        "after a note",
        "longer after a note",
        "beside its label",
        "row of texts",
        "login",
    ],
)
async def test_no_part_of_a_key_far_from_its_label_or_closing_quote_is_streamed(
    seed: int, before: str, length: int, after: str
) -> None:
    key = hashlib.shake_256(b"fictional").hexdigest(length // 2)
    answer = before + key + after
    assert key[:8] not in mask_secret_spans(answer)
    shown = await _shown("설명입니다. " * seed + answer + "끝. " * 200, seed)
    assert "[비밀값]" in shown and "끝. 끝." in shown
    assert not any(key[at : at + 8] in shown for at in range(length - 7))


@pytest.mark.parametrize("seed", range(12))
async def test_no_part_of_a_key_with_symbols_far_from_its_label_is_streamed(seed: int) -> None:
    letters = hashlib.shake_256(b"fictional").hexdigest(250)
    key = "".join(letters[at : at + 5] + "!@#$^&*"[at // 5 % 7] for at in range(0, 500, 5))
    note = "설명을 적습니다 " * 30
    shown = await _shown(f"API 키: hunter2 {note}{key} 입니다.\n" + "끝. " * 200, seed)
    assert "끝. 끝." in shown
    assert not any(key[at : at + 8] in shown for at in range(len(key) - 7))


@pytest.mark.parametrize("seed", range(24))
async def test_a_number_beside_an_escaped_label_is_not_streamed(seed: int) -> None:
    answer = json.dumps({"label": "API 키:", "value": 84720193})
    shown = await _shown("설명입니다. " * 7 + "가" * seed + answer + "\n" + "끝. " * 90, seed)
    assert "[비밀값]" in shown and "8472" not in shown


@pytest.mark.parametrize("stage", ["output", "tool_args", "tool_result"])
@pytest.mark.parametrize("layers", [1, 2])
@pytest.mark.parametrize("between", [" ", "\n"], ids=["one line", "several lines"])
@pytest.mark.parametrize("length", [280, 480, 640])
async def test_no_part_of_a_long_passphrase_in_json_is_streamed(
    stage: Stage, layers: int, between: str, length: int
) -> None:
    letters = hashlib.shake_256(b"fictional").hexdigest(length // 2)
    words = [letters[at : at + 9] for at in range(0, length, 9)]
    answer = between.join(" ".join(words[at : at + 5]) for at in range(0, len(words), 5))
    for name in ("password", "body")[:layers]:
        answer = json.dumps({"id": 7, name: answer})
    for seed in range(4):
        shown = await _shown("설정 예시입니다.\n" + answer + "\n" + "끝. " * 200, seed, stage)
        assert "비밀값" in shown and not any(word in shown for word in words)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("names_too", [False, True], ids=["keys", "keys and names"])
async def test_no_value_of_a_list_longer_than_the_window_is_streamed(
    names_too: bool, seed: int
) -> None:
    rules = BUILTIN_TEMPLATES["kr-minimum"]
    if names_too:
        people = Rule("people", ("kr",), frozenset({"output"}), "warn", frozenset({"PERSON"}))
        rules = replace(rules, rules=(*rules.rules, people))
    values = [f"Xk{n}!{hashlib.shake_256(bytes([n])).hexdigest(14)}" for n in range(18)]
    rows = [f"- {('운영', '개발', '검증')[n % 3]} 서버: {value}" for n, value in enumerate(values)]
    answer = (
        "담당자 김민준 과장에게 전달합니다.\n비밀번호:\n" + "\n".join(rows) + "\n" + "끝. " * 90
    )
    shown = await _shown(answer, seed, rules=rules)
    assert mask_secret_spans(answer).startswith(shown) and shown.count("[비밀값]") == len(values)


_SERVERS = ("운영 서버", "개발 DB", "검증 콘솔", "메일", "그룹웨어", "VPN")
_ABOUT = "10.20.30.1, 담당 김민준 과장, 12월 29일 변경, 다음 변경 3월 29일, 점검 완료"


_FAR = "배포 절차를 다시 적습니다.\n" * 90


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
@pytest.mark.parametrize(
    ("before", "row", "count"),
    [
        ("비밀번호: 서버별 목록\n", f"- {{name}} ({_ABOUT}): {{value}}\n", 18),
        ("비밀번호:\n", "- {name}: {value}\n- 계정: ops_admin\n", 45),
        ("비밀번호:\n", "- {name}: {value}\n\n", 75),
        ("API 키:\n", "{number}. {name}: {value}\n", 30),
        ("비밀번호:\n```text\n", f"- {{name}} ({_ABOUT}): {{value}}\n", 18),
        ("비밀번호: 서버별 목록\n```text\n", "- {name}: {value}\n", 45),
        ("API 키: 서비스별 정리\n\n```\n", f"- {{name}} ({_ABOUT}): {{value}}\n", 18),
        ("비밀번호:\n", "- {name} (ops-01): {value}\n", 60),
        ("비밀번호: 아래 참조\n```\n", "- {name}: {value}\n\n", 60),
        ("비밀번호: 아래 참조\n", "- {name}: {value}\n- 지점 {number}: 별도 문의\n", 45),
        ("비밀번호: 지점별\n", "\n[{number}층]\n- {name}: {value}\n- 창고: 미정\n", 45),
        ("비밀번호: 변경 완료\n", "- {name}: {value}\n", 60),
        ("비밀번호: 아래 참조\n", "- {name} {value} (12월 29일 변경, 담당 김민준 과장)\n", 30),
        ("비밀번호: 아래 참조\r\n", "- {name}: {value}\r\n- 창고: 미정\r\n", 45),
        ("AWS_SECRET_ACCESS_KEY: 아래 참조\n", "- {name}: {value}\n", 45),
        (
            f"비밀번호:\n{_FAR}",
            "- 키 {number}: sk-proj-{value}fictional0042\n",
            80,
        ),
    ],
    ids=[
        "long rows",
        "account",
        "blank lines",
        "numbers",
        "fenced",
        "fenced below a title",
        "fenced after a blank line",
        "names with a number",
        "fenced with blank lines",
        "items without a value",
        "headings",
        "listed by use",
        "notes after the value",
        "carriage returns",
        "below a setting",
        "far from the label",
    ],
)
async def test_a_list_longer_than_the_window_is_streamed_as_the_whole_answer_reads(
    template: str, before: str, row: str, count: int
) -> None:
    from app.guardrails.middleware import Guard, _StreamGuard

    rules = BUILTIN_TEMPLATES[template]
    values = [f"Xk{n}{hashlib.shake_256(bytes([n])).hexdigest(8)}" for n in range(count)]
    rows = [
        row.format(name=_SERVERS[n % len(_SERVERS)], number=n + 1, value=value)
        for n, value in enumerate(values)
    ]
    for seed in (0, 7):
        answer = "가" * seed + " 접속 정보입니다.\n" + before + "".join(rows)
        answer += "- harbor2231\n" + "끝. " * 200
        whole = await StreamRedactor(_StreamGuard(Guard(rules, None))).check(answer, "output")
        shown = await _shown(answer, seed, rules=rules)
        assert whole.startswith(shown) and whole.count("[비밀값]") >= count
        assert "끝. 끝." in shown and not any(value in whole for value in values)


@pytest.mark.parametrize("start_line", [9, 1012])
@pytest.mark.parametrize("numbered", _NUMBERED)
@pytest.mark.parametrize(
    ("head", "row"),
    [
        ("비밀번호: 변경 완료\n| 지점 | 비번 |\n|--|--|\n", "| {name} | {value} |\n"),
        ("DB 비밀번호:\n", "- {name}: {value}\n"),
        (
            "비밀번호:\n\n| 지점 | 계정 | 비번 |\n|--|--|--|\n| 창고 | admin | 미정 |\n",
            "| {name} | admin01 | {value} |\n",
        ),
        ("비밀번호: 아래 참조\n", "\n■ {name}\n- 본사: {value}\n- 판교: 미정\n"),
    ],
    ids=["table", "items", "accounts", "headings"],
)
async def test_a_long_list_with_line_numbers_is_streamed_as_the_whole_answer_reads(
    head: str, row: str, numbered: Callable[[str, int], str], start_line: int
) -> None:
    from app.guardrails.middleware import Guard, _StreamGuard

    rules = BUILTIN_TEMPLATES["kr-minimum"]
    values = [f"harbor{2000 + n * 37}" for n in range(40)]
    rows = [row.format(name=_SERVERS[n % len(_SERVERS)], value=v) for n, v in enumerate(values)]
    answer = numbered(
        " 접속 정보입니다.\n" + head + "".join(rows) + "마칩니다. " + "끝. " * 200, start_line
    )
    whole = await StreamRedactor(_StreamGuard(Guard(rules, None))).check(answer, "output")
    assert not any(value in whole for value in values)
    for seed in (0, 7):
        shown = await _shown(answer, seed, rules=rules)
        assert whole.startswith(shown) and "끝. 끝." in shown


@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("head", "row"),
    [
        ("비밀번호: 아래 참조\n", "- {name} {value} (12월 29일 변경, 담당 김민준 과장)\n"),
        ("비밀번호: 아래 참조\n", "\n■ {name}\n- 본사: {value}\n- 판교: 미정\n"),
        ("비밀번호: 아래 참조\n", "\n■ {name}\n\n- 본사: {value}\n- 판교: 미정\n"),
        ("비밀번호:\n", "- {name}: {value}\n- 창고: 별도 문의\n"),
        ("Password:\n", "- {name}: {value}\n- 창고: 별도 문의\n"),
        ("비밀번호 =\n", "- {name}: {value}!Qz\n"),
        ("비밀번호: 변경 완료\n", "- {name}: {value}\n"),
        ("비밀번호: 아래 참조\n", "- {name} - 계정: admin01, 비번: {value}\n"),
        ("비밀번호: 아래 참조\n", "- {name}: 계정 admin01 / 비밀번호 {value}\n"),
        ("비밀번호:\n| 지점 | 계정 | 비번 |\n|--|--|--|\n", "| {name} | admin01 | {value} |\n"),
    ],
    ids=[
        "notes",
        "headings",
        "headings above a blank line",
        "blank label",
        "in English",
        "equals sign",
        "explained",
        "beside an account",
        "after an account",
        "in a column",
    ],
)
async def test_a_long_list_of_passwords_chosen_by_people_is_streamed_as_it_reads(
    head: str, row: str, line_end: str
) -> None:
    values = [f"{('harbor', 'ocean', 'maple')[n % 3]}{2200 + n}" for n in range(48)]
    rows = "".join(row.format(name=_SERVERS[n % 6], value=v) for n, v in enumerate(values))
    answer = f"접속 정보입니다.\n{head}{rows}{'끝. ' * 200}".replace("\n", line_end)
    masked = mask_secret_spans(answer)
    assert not any(value in masked for value in values)
    for seed in range(4):
        assert masked.startswith(await _shown(answer, seed))


@pytest.mark.parametrize(
    "opened", ["", "조회 결과입니다: ", "```json\n"], ids=["bare", "after words", "fenced"]
)
@pytest.mark.parametrize(
    "head", ["아래 참조", "지점별로 다릅니다.", ""], ids=["below", "each", "blank"]
)
@pytest.mark.parametrize(
    "row",
    ["- {name}: {value}", "{number}. {name} {value} (12월 29일 변경)"],
    ids=["items", "notes"],
)
async def test_a_long_list_in_a_field_of_json_is_streamed_as_the_whole_answer_reads(
    row: str, head: str, opened: str
) -> None:
    names = ("본사", "판교", "부산", "대구", "광주", "대전")
    values = [f"{('harbor', 'ocean', 'maple')[n % 3]}{2200 + n}" for n in range(60)]
    rows = [row.format(name=names[n % 6], number=n + 1, value=v) for n, v in enumerate(values)]
    body = json.dumps({"body": "\n".join([f"비밀번호: {head}", *rows, "끝"])}, ensure_ascii=False)
    answer = f"{opened}{body}\n{'끝. ' * 200}"
    masked = mask_secret_spans(answer)
    assert not any(value in masked for value in values)
    for seed in range(4):
        assert masked.startswith(await _shown(answer, seed))


@pytest.mark.parametrize(
    ("head", "row"),
    [
        (
            "\n| 지점 | SSID | 비밀번호 | 비고 |\n|---|---|---|---|\n",
            "| {name} | HC_GUEST | {value} | 12월 30일 변경 |\n",
        ),
        ("", "\n### {name}\n\n- 와이파이: {value}\n"),
        ("- AWS_SECRET_ACCESS_KEY: 별도 전달\n", "- {name} 지점: {value}\n"),
        ("", "- {name}: {value}\n- AWS_SECRET_ACCESS_KEY: 별도 전달\n"),
    ],
    ids=["table", "headings", "below a setting", "between settings"],
)
def test_a_list_goes_on_wherever_what_is_shown_of_it_ends(head: str, row: str) -> None:
    label = "비밀번호: 아래 참조\n"
    rows = "".join(
        row.format(name=_SERVERS[n % 6], value=f"harbor{number}")
        for n, number in enumerate(range(2200, 2260))
    )
    shown = mask_secret_spans(f"{label}{head}{rows}")
    assert "harbor" not in shown
    for end in range(1_100, 1_300):
        kept, goes_on = end_of_stream(shown[:end], 1_000)
        assert goes_on and kept.startswith(label), shown[end - 20 : end]


@pytest.mark.parametrize("row", ["| {} | harbor{} |\n| 창고 | 미정 |\n", "- {}: harbor{}\n"])
async def test_a_label_with_a_long_note_is_kept_until_its_list_comes(row: str) -> None:
    note = "분기마다 바꾸는 값이며 담당자에게 문의합니다. " * 4
    rows = "".join(row.format(name, n) for n, name in enumerate(_SERVERS * 2, 2200))
    answer = f"접속 정보입니다.\n비밀번호: {note}아래 참조\n{rows}" + "끝. " * 60
    for size in range(12, 42):
        pieces = [answer[at : at + size] for at in range(0, len(answer), size)]
        shown = await _in_pieces(pieces, BUILTIN_TEMPLATES["kr-minimum"])
        assert mask_secret_spans(answer).startswith(shown) and "harbor" not in shown, size


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
async def test_no_value_is_streamed_that_changes_how_the_shown_part_of_its_line_reads(
    template: str,
) -> None:
    note = "예약 화면과 출입문 단말기에 함께 쓰는 값이며 바꾼 뒤에는 총무팀에 알려 주세요 " * 6
    values = [f"harbor{number}" for number in range(2231, 2243)]
    rows = "".join(f"- 본사 - 계정: admin01 ({note}), 비번: {value}\n" for value in values)
    answer = f"비밀번호: 아래 참조\n{rows}{'끝. ' * 60}"
    assert not any(value in mask_secret_spans(answer) for value in values)
    for seed in range(4):
        shown = await _shown(answer, seed, rules=BUILTIN_TEMPLATES[template])
        assert "admin01" in shown and not any(value in shown for value in values)


@pytest.mark.parametrize("above", ["", "접속 정보입니다.\n"], ids=["first line", "below a line"])
@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
async def test_a_list_that_starts_without_a_value_is_read_on_until_one_comes(
    template: str, above: str
) -> None:
    empty = [f"{name} (12월 29일 변경, 담당 김민준 과장): 별도 문의" for name in _SERVERS * 2]
    rows = [*empty, "본사: Kp7mWq2xZt9b", "판교: 미정"] * 3
    answer = f"{above}API 키: 아래 참고\n" + "\n".join([*rows, "끝. " * 200])
    for seed in range(4):
        shown = await _shown(answer, seed, rules=BUILTIN_TEMPLATES[template])
        assert mask_secret_spans(answer).startswith(shown) and "Kp7mWq2xZt9b" not in shown


@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("listed", "between"),
    [
        ("비밀번호:\n- 본사: harbor2231\n", "배포 절차를 다시 적습니다.\n"),
        ("비밀번호: 아래 참조\n- 본사: harbor2231\n\n", "배포 절차를 다시 적습니다.\n"),
        ("비밀번호 =\n- 본사: Xk29!aabQ7z\n", "- 창고: 별도 문의\n"),
        ("비밀번호: 매월 변경\n- 본사: Xk29!aabQ7z\n", "- 창고: 별도 문의\n"),
        ("비밀번호: 매월 변경\n- 본사: Xk29!aabQ7z\n\n■ 안내\n", "- 창고: 별도 문의\n"),
    ],
    ids=["blank label", "pointed at", "equals sign", "explained", "explained with a heading"],
)
async def test_a_list_that_has_ended_hides_nothing_later_in_a_stream(
    listed: str, between: str, line_end: str
) -> None:
    answer = f"{listed}{between * 90}- 영업: kim2024\n- 지원: lee2023\n{'끝. ' * 200}"
    answer = answer.replace("\n", line_end)
    for seed in range(4):
        shown = await _shown(answer, seed)
        assert mask_secret_spans(answer).startswith(shown) and "kim2024" in shown


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
@pytest.mark.parametrize(
    "head",
    ["비밀번호: 지점별", "Password: (per site)", "지점별 비밀번호: 아래 참조", "비밀번호: 점포별"],
)
async def test_a_long_list_below_a_mere_heading_is_streamed_as_the_whole_answer_reads(
    head: str, template: str
) -> None:
    values = [f"t{hashlib.shake_256(bytes([n])).hexdigest(3)}XgHD" for n in range(30)]
    rows = "".join(f"- {('본사', '판교', '부산')[n % 3]}: {v}\n" for n, v in enumerate(values))
    answer = f"접속 정보입니다.\n{head}\n{rows}" + "끝. " * 200
    whole = mask_secret_spans(answer)
    shown = await _in_pieces(answer, BUILTIN_TEMPLATES[template])
    assert head in whole and whole.count("[비밀값]") == len(values)
    assert "끝. 끝." in shown and whole.startswith(shown)


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
@pytest.mark.parametrize("piece", [1, 9])
async def test_the_name_of_an_item_is_not_judged_before_its_value_arrives(
    piece: int, template: str
) -> None:
    rows = "".join(f"- web{n}: t{n}XgHnjdWS8D\n" for n in range(10, 30))
    for ahead in range(0, 36, 2):
        answer = "가" * ahead + f"\n비밀번호: 지점별\n{rows}" + "끝. " * 100
        whole = mask_secret_spans(answer)
        pieces = [answer[at : at + piece] for at in range(0, len(answer), piece)]
        shown = await _in_pieces(pieces, BUILTIN_TEMPLATES[template])
        assert "- web29: [비밀값]\n" in whole
        assert "끝. 끝." in shown and whole.startswith(shown), ahead


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
async def test_the_words_before_a_label_are_read_with_it_wherever_the_window_ends(
    template: str,
) -> None:
    rows = "".join(f"- river{n}71\n" for n in range(10, 40))
    for ahead in range(0, 144, 4):
        answer = "가" * ahead + f" 서버별 비밀번호: Falcon!8812 (본사)\n{rows}" + "끝. " * 100
        whole = mask_secret_spans(answer)
        shown = await _in_pieces(answer, BUILTIN_TEMPLATES[template])
        assert "서버별 비밀번호: [비밀값] (본사)" in whole and whole.count("[비밀값]") > 20
        assert "끝. 끝." in shown and whole.startswith(shown), ahead


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic", "kr-default"])
@pytest.mark.parametrize(
    ("before", "row"),
    [
        (
            "password := 변경됨 → LANTE53726\\n끝PASSWORD:[meadowWinter]로 바꿨습니다\n비밀번호:\n",
            "- 운영: Rk{number}!mZq2Lp\n",
        ),
        ("- 비밀번호:\n```text\n" + "- 서버: web-prod-01\n" * 80, "- pebble-17{number}\n"),
    ],
    ids=["below a line that reads another way once hidden", "in a fence far from its start"],
)
async def test_a_list_is_streamed_as_the_whole_answer_reads_whatever_is_shown_above_it(
    before: str, row: str, template: str
) -> None:
    answer = before + "".join(row.format(number=n) for n in range(10, 34)) + "끝. " * 100
    whole = mask_secret_spans(answer)
    shown = await _in_pieces(answer, BUILTIN_TEMPLATES[template])
    assert whole.count("[비밀값]") >= 24
    assert "끝. 끝." in shown and whole.startswith(shown)


@pytest.mark.parametrize(
    ("template", "step"), [("kr-minimum", 10), ("common-basic", 2), ("kr-default", 40)]
)
@pytest.mark.parametrize(
    "written",
    [
        "비밀번호: 운영\n\n{value}\n---\n",
        "비밀번호: 운영\n```text\n{value}\n```\n",
        f"비밀번호: {'설명을 적습니다 ' * 28}\n{{value}}\n",
        "비밀번호: 변경 완료 →\n{value}\n",
    ],
    ids=["blank line", "fence", "long note", "arrow"],
)
async def test_a_value_below_its_label_is_not_streamed_wherever_the_window_ends(
    template: str, step: int, written: str
) -> None:
    for before in range(0, 260, step):
        answer = "가" * before + "\n" + written.format(value="Xk29!aabQ7z") + "끝. " * 90
        shown = await _shown(answer, before, rules=BUILTIN_TEMPLATES[template])
        assert "Xk29!" not in shown and "[비밀값]" in shown, before


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic"])
@pytest.mark.parametrize(
    "form",
    [
        "- 비밀번호:\n" + "- 서버: web-prod-01\n" * 80 + "- 운영: harbor2231\n",
        "비밀번호: 아래 표 참고\n(12월 29일 기준)\n| 지점 | 담당 |\n|--|--|\n"
        + "| 본사 3층 | kim2024 |\n" * 80,
        "- 주제: 보안 점검\n- 비밀번호: 아래 참고\n" + "- 진행: kim2024\n" * 80,
        f"- 신청: {'총무팀 창구에 내 주세요 ' * 16}비밀번호:\n- 본사: harbor2231\n",
    ],
    ids=["fields", "columns", "fields below another", "fields below a long one"],
)
async def test_a_form_longer_than_the_window_is_streamed_as_the_whole_answer_reads(
    form: str, template: str
) -> None:
    answer = form + "끝. " * 90
    shown = await _shown(answer, 3, rules=BUILTIN_TEMPLATES[template])
    assert mask_secret_spans(answer) == answer
    assert "끝. 끝." in shown and answer.startswith(shown)


@pytest.mark.parametrize(
    "shown",
    [
        "비밀번호: 담당자에게 문의\n" + "화면을 잠가 주세요 " * 5_000,
        "비밀번호: 담당자에게 문의 " + "화면을 잠가 주세요 " * 5_000 + "\n- 운영: [비밀값]\n",
        "비밀번호:\n" + "- 운영: [비밀값]\n" * 5_000,
    ],
    ids=["paragraph", "label in a paragraph", "list"],
)
def test_an_answer_is_read_again_from_a_bounded_part_of_what_is_shown(shown: str) -> None:
    kept, _ = end_of_stream(shown, 1_000)
    assert len(kept) < 1_500 and kept.endswith(shown[-900:])


def test_no_line_of_a_list_is_kept_twice_to_read_the_rest_of_it_with() -> None:
    head = ["접속 정보입니다.", "비밀번호: 아래 참조"]
    rows = [f"- {number}층: 별도 문의" for number in range(10, 160)]
    rows[70] = "- 판교: [비밀값]"
    for count in range(1, len(rows)):
        kept, goes_on = end_of_stream("\n".join([*head, *rows[:count], ""]), 1_000)
        lines = kept.splitlines()
        assert goes_on and lines[:2] == head and len(lines) == len(set(lines))


def test_what_follows_a_place_in_a_text_reads_the_same_once_its_secrets_are_hidden() -> None:
    first, between, last = "비밀번호: ", " 담당 김민준\n비밀번호: ", " 끝"
    text = f"{first}harbor2231{between}Xk29!aabQ7z{last}"
    found = detect(text, ["common"])
    applied = apply(text, found, BUILTIN_TEMPLATES["kr-minimum"], "output", b"")
    assert applied.text == f"{first}[비밀값]{between}[비밀값]{last}"
    inside = [at for finding in found for at in range(finding.start, finding.end)]
    for at in range(len(text)):
        rest = applied.text[applied.place(at) :]
        assert rest.startswith("[비밀값]") if at in inside else rest[0] == text[at]
        assert rest.count("[비밀값]") == sum(at < finding.end for finding in found)


@pytest.mark.parametrize("template", ["kr-minimum", "common-basic"])
@pytest.mark.parametrize("label", ["비밀번호:", "API 키 :", "비밀번호: 서버별 목록"])
async def test_a_list_is_hidden_wherever_its_answer_is_parted(label: str, template: str) -> None:
    values = [f"Xk{n}!{hashlib.shake_256(bytes([n])).hexdigest(6)}" for n in range(14)]
    rows = "".join(
        f"- {('운영', '신규 (ops-01)')[n % 2]}: {value}\n" for n, value in enumerate(values)
    )
    answer = "설명입니다. " * 20 + f"\n{label}\n{rows}" + "끝. " * 90
    whole = mask_secret_spans(answer)
    assert not any(value in whole for value in values)
    for at in range(answer.index(label), answer.index("끝.")):
        shown = await _in_pieces((answer[:at], answer[at:]), BUILTIN_TEMPLATES[template])
        assert "끝. 끝." in shown and whole.startswith(shown), at


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_what_is_on_the_screen_changes_nothing_after_it_when_read_from_the_middle(
    action: Action, seed: int
) -> None:
    phone = Rule("phone", ("kr",), frozenset({"output"}), action, frozenset({"PHONE"}))
    base = BUILTIN_TEMPLATES["kr-minimum"]
    rules = replace(base, rules=(*base.rules, phone))
    rows = [f"비밀번호: 8자 이상\n\n{'가' * (n % 23)} 9010-1234-5678\n\n" for n in range(150)]
    answer = "".join(rows) + "끝. " * 90
    shown = await _shown(answer, seed, rules=rules)
    assert answer.startswith(shown) and shown.count("9010-1234-5678") == len(rows)


@pytest.mark.parametrize("stage", ["output", "tool_args"])
async def test_a_placeholder_with_spaces_is_not_cut_while_it_is_streamed(stage: Stage) -> None:
    link = "https://api.example.com/v1/items?key=<YOUR API KEY>&page=1"
    for before in range(0, 240, 5):
        answer = "가" * before + f" 요청 주소: {link}\n\n" + "끝. " * 90
        shown = await _shown(answer, before, stage)
        assert link in shown and answer.startswith(shown), before


async def test_the_words_after_a_long_hidden_value_are_shown_whole() -> None:
    for length in range(470, 512, 2):
        key = hashlib.shake_256(b"fictional").hexdigest(length // 2)
        line = f'API_KEY="{key}" restarted the server tonight. '
        shown = await _shown(line + "끝. " * 200, length)
        assert key[:8] not in shown and "restarted the server tonight." in shown, length


@pytest.mark.parametrize("seed", range(12))
async def test_a_field_on_a_line_of_json_is_not_streamed(seed: int) -> None:
    body = "접속 안내\n" + "설명입니다.\n" * (16 + seed) + "password: Xk29aabQ7z\n" + "끝.\n" * 90
    shown = await _shown(json.dumps({"body": body}, ensure_ascii=False), seed, "tool_args")
    assert "비밀값이 포함되어" in shown and not any(part in shown for part in ("Xk29", "bQ7z"))


async def test_a_long_word_that_is_no_secret_is_shown_in_full_and_checked_in_bursts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.guardrails.middleware import Guard, _StreamGuard

    guard = _StreamGuard(Guard(BUILTIN_TEMPLATES["kr-minimum"], None))
    check, checked = guard.check, list[int]()

    async def counted(texts: Sequence[str], stage: Stage) -> list[Applied]:
        checked.append(len(texts[0]))
        return await check(texts, stage)

    monkeypatch.setattr(guard, "check", counted)
    redactor = StreamRedactor(guard)
    word = "".join(f"/part{n}" for n in range(400))
    answer = f"주소는 https://example.com{word} 입니다. " + "끝. " * 200
    shown = "".join([await redactor.feed(("answer", 0), c, "output") for c in answer])
    assert answer.startswith(shown) and len(answer) - len(shown) < LOOKBACK + BURST
    assert sum(checked) < 4 * len(answer)


async def test_a_later_value_on_a_long_line_is_not_judged_before_the_rest_arrives() -> None:
    value = "무지개우산"
    for filler in range(280, 480, 7):
        line = (
            f"API 키: hunter2 {('설명을 적습니다 ' * 60)[:filler]} 비밀번호: {value} "
            + "설명을 적습니다 " * 25
            + "zq81fictional0042 "
        )
        assert value not in mask_secret_spans(line)
        assert value not in await _shown(line + "설명을 적습니다 " * 90, filler), filler


@pytest.mark.parametrize(
    ("value", "secret"),
    [
        ("VARCHAR(255)", False),
        ("string", False),
        ("${DB_PASSWORD}", False),
        ("8자 이상", False),
        ("demo-1234", True),
        ("password", True),
        ("confirm_password", True),
    ],
)
def test_a_named_argument_holds_a_secret_unless_it_describes_one(value: str, secret: bool) -> None:
    assert bool(argument_findings(("columns", "password"), value, [])) is secret


@pytest.mark.parametrize(
    ("inputs", "refused"),
    [
        ({"schema": {"password": {"type": "string", "minLength": 8}}}, False),
        ({"password": "string"}, False),
        ({"password": "letmein"}, True),
        ({"password": {"value": "letmein"}}, True),
        ({"password": 12345678}, True),
        ({"password": 42}, True),
        ({"link": "https://finance.example.com/?code=005930"}, False),
    ],
)
async def test_an_unattended_request_may_describe_a_password_field(
    db: AsyncSession, inputs: dict[str, object], refused: bool
) -> None:
    await _default(db)
    if refused:
        with pytest.raises(AppError) as caught:
            await require_unattended_input(db, TEST_TENANT_ID, {None}, inputs)
        assert caught.value.status == 422
        return
    await require_unattended_input(db, TEST_TENANT_ID, {None}, inputs)

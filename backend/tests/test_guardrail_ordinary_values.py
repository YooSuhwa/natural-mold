"""The default policy blocks credentials, not the code and rules that talk about them."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.guardrails.checkpoint_input import require_unattended_input
from app.guardrails.detectors import argument_findings, detect, mask_secret_spans
from app.guardrails.policy import resolve
from app.guardrails.rules import BUILTIN_TEMPLATES, RuleSet
from app.guardrails.stream import StreamRedactor
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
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
"""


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
    ],
)
def test_text_about_a_credential_is_not_a_secret(text: str) -> None:
    assert [text[f.start : f.end] for f in detect(text, ["common"]) if f.entity == "SECRET"] == []
    assert mask_secret_spans(text) == text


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
    ],
)
def test_the_credential_itself_is_still_a_secret(text: str, secret: str) -> None:
    assert any(f.entity == "SECRET" for f in detect(text, ["common"]))
    assert secret in text and secret not in mask_secret_spans(text)


async def _default(db: AsyncSession) -> RuleSet:
    from tests.authz.d04_support import seed_scope

    await seed_scope(db)
    rules = await resolve(db, TEST_TENANT_ID, None, "standard")
    assert rules is not None and rules.template == "builtin:kr-minimum"
    return rules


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


@pytest.mark.parametrize("seed", range(20))
async def test_streamed_code_is_shown_as_written_and_a_streamed_secret_never_is(seed: int) -> None:
    from app.guardrails.middleware import Guard, _StreamGuard

    redactor = StreamRedactor(_StreamGuard(Guard(BUILTIN_TEMPLATES["kr-minimum"], None)))

    async def stream(text: str) -> str:
        shown, position = "", 0
        while position < len(text):
            size = 1 + (position * 7 + seed) % 12
            shown += await redactor.feed(("answer", 0), text[position : position + size], "output")
            position += size
        redactor.drop(("answer", 0))
        return shown

    answer = CODE + "끝.\n" * 90
    code = await stream(answer)
    assert LOGIN in code and answer.startswith(code)
    secret = await stream("설명입니다. " * (16 + seed) + "password: hunter2\n" + "끝. " * 90)
    assert "[비밀값]" in secret and "hunter" not in secret and "ter2" not in secret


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

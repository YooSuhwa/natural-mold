"""Company-selected Tavily key. Only the metered search path may use it."""

from app.credentials.authenticate import GenericAuth
from app.credentials.domain import CredentialDefinition, TestRequestSpec
from app.credentials.field import FieldDef, FieldKind

definition = CredentialDefinition(
    key="tavily",
    display_name="Tavily",
    scopes=("tenant",),
    hosts=("api.tavily.com",),
    properties=[
        FieldDef(
            name="api_key",
            display_name="API Key",
            kind=FieldKind.PASSWORD,
            required=True,
            type_options={"password": True},
        )
    ],
    authenticate=GenericAuth(
        properties={"headers": {"Authorization": "=Bearer {{ $credentials.api_key }}"}}
    ),
    test=TestRequestSpec(
        request={
            "method": "POST",
            "url": "https://api.tavily.com/search",
            "json": {"query": "connection test", "search_depth": "basic", "max_results": 1},
        },
        rules=[{"type": "responseCode", "value": 200}],
    ),
)

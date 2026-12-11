"""A corpus of credentials as people paste them, each with the exact text the masker must give back,
and a list of lookalikes that must come back unchanged. Every secret is built from parts at run
time, so no scanner sees a literal credential in this file. @V@ and @W@ stand for two secret
values, @B@ for a base64 payload, @R@ for the marker, and the other @NAME@ words for token shapes.
Masking twice must change nothing, and has_secret must agree with mask."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import secrets, textclean

C = chr(58)  # file and line references are built with it, so no breadcrumb pattern reads them
PARTS = {
    "@T@": "Zx9Qw3Lk" + "7Vb2Nm5Rt8",
    "@SLACK_URL@": "https://hooks.slack.com/services/T0000000/B0000000/"
    + "Zx9Qw3Lk"
    + "7Vb2Nm5Rt8",
    "@DISCORD_URL@": "https://discord.com/api/webhooks/123456789/" + "Zx9Qw3Lk" + "7Vb2Nm5Rt8",
    "@V@": "example" + "value" + "4821",
    "@W@": "second" + "value" + "7733",
    "@B@": "ZXhhbXBs" + "ZTp2YWx1" + "ZQ==",
    "@GH@": "gh" + "p_" + "a1B2c3D4e5" * 3,
    "@AWS@": "AK" + "IA" + "ABCDEFGH12345678",
    "@SK@": "sk" + "-" + "x1y2z3w4v5" * 3,
    "@SLACK@": "xox" + "b-123456-abcdef",
    "@JWT@": "ey" + "JhbGciOiJIUzI1" + ".ey" + "JzdWIiOiIxMjM0" + ".c2lnbmF0dXJl",
    "@STRIPE@": "sk" + "_live_" + "a1B2c3D4e5F6",
    "@GOOGLE@": "AI" + "za" + "SyA1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q",
    "@PEM@": "-----BEGIN RSA "
    + "PRIVATE KEY-----\nMIIEabc\nqwerty\n-----END RSA "
    + "PRIVATE KEY-----",
    "@R@": secrets.REDACTED,
}
VALUES = [PARTS[name] for name in ("@V@", "@W@", "@B@", "@GH@", "@AWS@", "@SK@", "@SLACK@", "@T@")]


def fill(text: str) -> str:
    for name, value in PARTS.items():
        text = text.replace(name, value)
    return text


JSON_ESCAPED = '{"body":"{\\"password\\":\\"@V@\\",\\"token\\":\\"@W@\\"}"}'
JSON_ESCAPED_OUT = '{"body":"{\\"password\\":\\"@R@\\",\\"token\\":\\"@R@\\"}"}'
DIGEST = (
    'Authorization: Digest username="alice", realm="service", nonce="abc123", uri="/x", '
    'response="@V@"'
)
HTTP = "GET /x HTTP/1.1\nHost: example.com\nAuthorization: Bearer @V@\nCookie: sid=@V@\nAccept: */*"
HTTP_OUT = (
    "GET /x HTTP/1.1\nHost: example.com\nAuthorization: Bearer @R@\nCookie: sid=@R@\nAccept: */*"
)

# (what was pasted, what must come out)
CASES = [
    # JSON, compact and pretty, nested, in arrays, escaped inside a string
    ('{"password":"@V@","token":"@W@"}', '{"password":"@R@","token":"@R@"}'),
    ('{"user":"ada","password":"@V@","n":1}', '{"user":"ada","password":"@R@","n":1}'),
    (
        '{\n  "user": "ada",\n  "password": "@V@",\n  "port": 5432\n}',
        '{\n  "user": "ada",\n  "password": "@R@",\n  "port": 5432\n}',
    ),
    (
        '{"db": {"host": "h", "password": "@V@"}, "ok": true}',
        '{"db": {"host": "h", "password": "@R@"}, "ok": true}',
    ),
    ('[{"api_key": "@V@"}, {"api_key": "@W@"}]', '[{"api_key": "@R@"}, {"api_key": "@R@"}]'),
    (
        '{"secrets": {"db": "@V@", "api": "@W@", "n": 3}}',
        '{"secrets": {"db": "@R@", "api": "@R@", "n": [redacted]}}',
    ),
    ('{"api_keys": ["@V@", "@W@"], "n": 1}', '{"api_keys": ["@R@", "@R@"], "n": 1}'),
    ("{'password': '@V@', 'user': 'ada'}", "{'password': '@R@', 'user': 'ada'}"),
    (JSON_ESCAPED, JSON_ESCAPED_OUT),
    (
        '{"Authorization":"Basic @B@","Cookie":"sid=@V@"}',
        '{"Authorization":"Basic @R@","Cookie":"sid=@R@"}',
    ),
    (
        '{"Authorization": "Digest username=\\"alice\\", realm=\\"svc\\", response=\\"@V@\\""}',
        '{"Authorization": "Digest @R@"}',
    ),
    ('{"Proxy-Authorization":"Bearer @V@"}', '{"Proxy-Authorization":"Bearer @R@"}'),
    ('{"x-api-key":"@V@","accept":"*/*"}', '{"x-api-key":"@R@","accept":"*/*"}'),
    ('{"client_secret":"@V@","client_id":"abc"}', '{"client_secret":"@R@","client_id":"abc"}'),
    ('{"password":12345678}', '{"password":[redacted]}'),
    ("{password: '@V@', token: \"@W@\"}", "{password: @R@, token: @R@}"),
    ('{"token": "@V@", "cut', '{"token": "@R@", "cut'),
    ('{"Set-Cookie":"sid=@V@; Path=/; HttpOnly"}', '{"Set-Cookie":"sid=@R@; Path=/; HttpOnly"}'),
    # YAML
    ("password: @V@", "password: @R@"),
    (
        'db:\n  host: h\n  password: "@V@"\n  port: 5432',
        "db:\n  host: h\n  password: @R@\n  port: 5432",
    ),
    ("secrets:\n  db: @V@\n  api: @W@\nname: x", "secrets:\n  db: @R@\n  api: @R@\nname: x"),
    ("api_keys:\n  - @V@\n  - @W@\nnext: 1", "api_keys:\n  - @R@\n  - @R@\nnext: 1"),
    (
        "private_key: |\n  MIIEvAIBADANexample\n  QUJDREVGR0hJSktM\nnext: 1",
        "private_key: |\n  @R@\n  @R@\nnext: 1",
    ),
    ("{password: @V@, user: ada}", "{password: @R@, user: ada}"),
    ("- name: DB_PASSWORD\n  value: @V@", "- name: DB_PASSWORD\n  value: @R@"),
    ('- name: "API_TOKEN"\n  value: "@V@"', '- name: "API_TOKEN"\n  value: "@R@"'),
    ("token: @V@ # rotate monthly", "token: @R@ # rotate monthly"),
    # .env and shell assignments
    ("PASSWORD=@V@", "PASSWORD=@R@"),
    ('export API_KEY="@V@"', "export API_KEY=@R@"),
    ("export TOKEN='@V@ with space'", "export TOKEN=@R@"),
    ("DATABASE_PASSWORD=@V@ # comment", "DATABASE_PASSWORD=@R@ # comment"),
    ("PGPASSWORD=@V@ psql -h host", "PGPASSWORD=@R@ psql -h host"),
    ("AWS_SECRET_ACCESS_KEY=@V@", "AWS_SECRET_ACCESS_KEY=@R@"),
    ("SECRET_KEY_BASE=@V@\nOTHER=1", "SECRET_KEY_BASE=@R@\nOTHER=1"),
    ("MYSQL_PWD=@V@ mysql -u root", "MYSQL_PWD=@R@ mysql -u root"),
    ('password = "@V@"', "password = @R@"),
    ('config.api_key = "@V@"', "config.api_key = @R@"),
    ('env["PASSWORD"] = "@V@"', 'env["PASSWORD"] = "@R@"'),
    ('client = Client(api_key="@V@", timeout=5)', "client = Client(api_key=@R@, timeout=5)"),
    ('password: str = "@V@"', "password: str = @R@"),
    ("Set password=@V@; then restart.", "Set password=@R@; then restart."),
    ("(token: @V@)", "(token: @R@)"),
    ("Note token: @V@ then go", "Note token: @R@ then go"),
    ("`export TOKEN=@V@`", "`export TOKEN=@R@`"),
    ("- **Password:** @V@", "- **Password:** @R@"),
    ("password=\nNext steps", "password=@R@\nNext steps"),
    ("token: >\n  @V@\nnext: 1", "token: >\n  @R@\nnext: 1"),
    ("ENV DB_PASSWORD @V@", "ENV DB_PASSWORD @R@"),
    ("aws configure set aws_secret_access_key @V@", "aws configure set aws_secret_access_key @R@"),
    ("mysql -u root -p@V@ db", "mysql -u root -p@R@ db"),
    # pasted forms from flags, code, YAML and headers
    (
        "docker login registry.example.com -u ada -p @V@",
        "docker login registry.example.com -u ada -p @R@",
    ),
    ("curl -uada:@V@ https://example.com", "curl -uada:@R@ https://example.com"),
    ("redis-cli -a @V@ PING", "redis-cli -a @R@ PING"),
    ("redis-cli --pass @V@ PING", "redis-cli --pass @R@ PING"),
    ('gh auth login --with-token <<< "@V@"', "gh auth login --with-token <<< @R@"),
    ('requests.get(url, auth=("ada", "@V@"))', 'requests.get(url, auth=("ada", "@R@"))'),
    ('var password string = "@V@"', "var password string = @R@"),
    ('let password: &str = "@V@";', "let password: &str = @R@;"),
    ('headers.Authorization = "Basic @B@";', 'headers.Authorization = "Basic @R@";'),
    ("`password`: `@V@`", "`password`: `@R@`"),
    ("API key: @V@", "API key: @R@"),
    ("export PASSWORD='$Jf4!n2Q'", "export PASSWORD=@R@"),
    ('{"password":"$Jf4!n2Q"}', '{"password":"@R@"}'),
    ("export API_KEY=\\\n  @V@", "export API_KEY=\\\n  @R@"),
    ('{"password":\n"@V@"}', '{"password":\n"@R@"}'),
    ("Authorization:\n  Basic @B@", "Authorization:\n  Basic @R@"),
    ("export PASSWORD=foo\\ bar@V@", "export PASSWORD=@R@"),
    ("host=db password=dev\\ pass@V@ dbname=app", "host=db password=@R@ dbname=app"),
    ("api_keys: [@V@, @W@]", "api_keys: [@R@, @R@]"),
    ("secrets: {db: @V@, api: @W@}", "secrets: {db: @R@, api: @R@}"),
    ("password: &anchor @V@", "password: &anchor @R@"),
    ("password: !!str @V@", "password: !!str @R@"),
    ("password: correct horse battery staple", "password: @R@"),
    (
        '{"body": "{\\"api_keys\\": [\\"@V@\\", \\"@W@\\"]}"}',
        '{"body": "{\\"api_keys\\": [\\"@R@\\", \\"@R@\\"]}"}',
    ),
    (
        "- name: DB_PASSWORD\n  # the database\n  value: @V@",
        "- name: DB_PASSWORD\n  # the database\n  value: @R@",
    ),
    ('secret_string = jsonencode("@V@")', 'secret_string = jsonencode("@R@")'),
    ('password = SecretStr("@V@")', 'password = SecretStr("@R@")'),
    (
        "Set-Cookie: SID=@V@; Path=/, SID2=@W@; Path=/",
        "Set-Cookie: SID=@R@; Path=/, SID2=@R@; Path=/",
    ),
    ("Authorization: SCRAM-SHA-256 sid=@B@,data=@V@", "Authorization: SCRAM-SHA-256 @R@"),
    (
        "Authorization: AWS4-ECDSA-P256-SHA256 Credential=@AWS@/20261127/s3/aws4_request, "
        "SignedHeaders=host, Signature=@V@",
        "Authorization: AWS4-ECDSA-P256-SHA256 @R@",
    ),
    # several credentials in one paste, repeated keys, nested and arrays of objects
    ('{"password":"@V@","password":"@W@"}', '{"password":"@R@","password":"@R@"}'),
    (
        '{"a":{"token":"@V@"},"b":{"token":"@W@"},"password":"@V@"}',
        '{"a":{"token":"@R@"},"b":{"token":"@R@"},"password":"@R@"}',
    ),
    (
        '[{"token":"@V@","password":"@W@"},{"token":"@W@","password":"@V@"}]',
        '[{"token":"@R@","password":"@R@"},{"token":"@R@","password":"@R@"}]',
    ),
    (
        '{"users":[{"name":"a","password":"@V@"},{"name":"b","api_key":"@W@"}],"secret":"@V@"}',
        '{"users":[{"name":"a","password":"@R@"},{"name":"b","api_key":"@R@"}],"secret":"@R@"}',
    ),
    ("password=@V@ token=@W@ api_key=@V@", "password=@R@ token=@R@ api_key=@R@"),
    ("a=1&password=@V@&token=@W@&secret=@V@&b=2", "a=1&password=@R@&token=@R@&secret=@R@&b=2"),
    (
        '{"headers":{"Authorization":"Bearer @V@","Cookie":"a=@W@; b=@V@",'
        '"X-Api-Key":"@W@"},"n":1}',
        '{"headers":{"Authorization":"Bearer @R@","Cookie":"a=@R@; b=@R@",'
        '"X-Api-Key":"@R@"},"n":1}',
    ),
    ("password: @V@\npassword: @W@", "password: @R@\npassword: @R@"),
    (
        "PGPASSWORD=@V@ psql 'postgres://u:@W@@h/db' --password=@V@",
        "PGPASSWORD=@R@ psql 'postgres://u:@R@@h/db' --password=@R@",
    ),
    ('token: "@V@" and then log in', "token: @R@ and then log in"),
    # more pasted forms, from shell continuations to markdown
    (
        "curl \\\n  -u ada:@V@ \\\n  https://example.com",
        "curl \\\n  -u ada:@R@ \\\n  https://example.com",
    ),
    (
        "docker login -u ada \\\n  -p @V@ registry.example.com",
        "docker login -u ada \\\n  -p @R@ registry.example.com",
    ),
    ("mysql \\\n  -u root -p@V@ db", "mysql \\\n  -u root -p@R@ db"),
    (
        "curl -b 'session=@V@; csrf=@W@' https://example.com",
        "curl -b 'session=@R@; csrf=@R@' https://example.com",
    ),
    ('password = os.getenv("PASSWORD", "@V@")', 'password = os.getenv("PASSWORD", "@R@")'),
    (
        'const password = process.env.PASSWORD || "@V@";',
        'const password = process.env.PASSWORD || "@R@";',
    ),
    (
        'new Headers([["Authorization", "Basic @B@"]])',
        'new Headers([["Authorization", "Basic @R@"]])',
    ),
    ('headers = [("Authorization", "Basic @B@")]', 'headers = [("Authorization", "Basic @R@")]'),
    ('{"password":"$uper@V@"}', '{"password":"@R@"}'),  # codespell:ignore uper
    ("password: |\n  correct horse battery staple", "password: |\n  @R@"),
    ('{"db password": "@V@"}', '{"db password": "@R@"}'),
    ('const password =\n    "@V@";', "const password =\n    @R@;"),
    (
        "Server=sql;User Id=sa;Password=correct horse battery staple;",
        "Server=sql;User Id=sa;Password=@R@;",
    ),
    (
        "jdbc:sqlserver://localhost;user=sa;password={correct horse battery staple};"
        "databaseName=app",
        "jdbc:sqlserver://localhost;user=sa;password=@R@;databaseName=app",
    ),
    ("user:my/secret/@V@@tcp(127.0.0.1:3306)/dbname", "user:@R@@tcp(127.0.0.1:3306)/dbname"),
    ("**password**: correct horse battery staple", "**password**: @R@"),
    ("Authorization: Basic\n @B@", "Authorization: Basic\n @R@"),
    ("Authorization: AWS @AWS@:@V@", "Authorization: AWS @R@"),
    # key words that are short or end in key
    ("DB_PASS=@V@", "DB_PASS=@R@"),
    ("SMTP_PASS=@V@ SMTP_USER=a", "SMTP_PASS=@R@ SMTP_USER=a"),
    ("pass: @V@", "pass: @R@"),
    ('{"pass":"@V@"}', '{"pass":"@R@"}'),
    ("docker run -e DB_PW=@V@ img", "docker run -e DB_PW=@R@ img"),
    ("PGPASS=@V@", "PGPASS=@R@"),
    ("ENCRYPTION_KEY=@V@", "ENCRYPTION_KEY=@R@"),
    ("SIGNING_KEY=@V@\nJWT_KEY=@W@", "SIGNING_KEY=@R@\nJWT_KEY=@R@"),
    ("service_role_key: @V@", "service_role_key: @R@"),
    (
        "https://s3.example.com/x?X-Amz-Signature=@V@&X-Amz-Credential=@W@",
        "https://s3.example.com/x?X-Amz-Signature=@R@&X-Amz-Credential=@R@",
    ),
    ("x-functions-key: @V@", "x-functions-key: @R@"),
    # calls, XML, token-only URLs, query keys and webhooks
    ("define('DB_PASSWORD', '@T@');", "define('DB_PASSWORD', '@R@');"),
    ('os.Setenv("API_KEY", "@T@")', 'os.Setenv("API_KEY", "@R@")'),
    ('props.put("password", "@T@")', 'props.put("password", "@R@")'),
    ('req.Header.Set("X-Api-Key", "@T@")', 'req.Header.Set("X-Api-Key", "@R@")'),
    ("<password>@T@</password>", "<password>@R@</password>"),
    (
        "<server><id>x</id><password>@T@</password></server>",
        "<server><id>x</id><password>@R@</password></server>",
    ),
    (
        "git clone https://@T@@github.com/org/repo.git",
        "git clone https://@R@@github.com/org/repo.git",
    ),
    ("GET /api/v1/users?key=@T@ HTTP/1.1", "GET /api/v1/users?key=@R@ HTTP/1.1"),
    ("https://x.example.com/?a=1&sig=@T@%3D&se=2030", "https://x.example.com/?a=1&sig=@R@&se=2030"),
    ("GET /cb?code=@T@&state=abc HTTP/1.1", "GET /cb?code=@R@&state=abc HTTP/1.1"),
    ("post @SLACK_URL@ now", "post @R@ now"),
    ("post @DISCORD_URL@ now", "post @R@ now"),
    ("Authorization: Zoho-oauthtoken @T@", "Authorization: Zoho-oauthtoken @R@"),
    ("auth:\n  type: basic\n  password: @V@", "auth:\n  type: basic\n  password: @R@"),
    # connection strings and query strings
    ("Password=@V@;User Id=sa", "Password=@R@;User Id=sa"),
    (
        "Server=tcp:db,1433;Database=x;User Id=sa;Password=@V@;Encrypt=true;",
        "Server=tcp:db,1433;Database=x;User Id=sa;Password=@R@;Encrypt=true;",
    ),
    ("host=db user=app password=@V@ dbname=x", "host=db user=app password=@R@ dbname=x"),
    ("host=db password='@V@ x' dbname=x", "host=db password=@R@ dbname=x"),
    (
        "AccountKey=@B@;EndpointSuffix=core.windows.net",
        "AccountKey=@R@;EndpointSuffix=core.windows.net",
    ),
    ('DB_URL="postgres://user:@V@@host:5432/db"', 'DB_URL="postgres://user:@R@@host:5432/db"'),
    (
        "https://example.com/cb?access_token=@V@&state=xyz",
        "https://example.com/cb?access_token=@R@&state=xyz",
    ),
    ("https://example.com/api?page=2&token=@V@", "https://example.com/api?page=2&token=@R@"),
    ("https://example.com/?api_key=@V@", "https://example.com/?api_key=@R@"),
    # URLs with a password
    ("postgresql://user:@V@@host/db", "postgresql://user:@R@@host/db"),
    ("https://ada:@V@@example.com/x?y=1", "https://ada:@R@@example.com/x?y=1"),
    ("redis://:@V@@cache:6379", "redis://:@R@@cache:6379"),
    (
        "mongodb+srv://app:@V@@cluster0.example.net/db?retryWrites=true",
        "mongodb+srv://app:@R@@cluster0.example.net/db?retryWrites=true",
    ),
    ("amqp://guest:@V@@rabbit:5672/vhost", "amqp://guest:@R@@rabbit:5672/vhost"),
    ("user:@V@@tcp(db:3306)/app", "user:@R@@tcp(db:3306)/app"),
    (
        "git clone https://ada:@GH@@github.com/org/repo.git",
        "git clone https://ada:@R@@github.com/org/repo.git",
    ),
    # CLI flags
    ("x --password @V@ -q", "x --password @R@ -q"),
    ("x --password=@V@", "x --password=@R@"),
    ("run --api-key @V@ --verbose", "run --api-key @R@ --verbose"),
    ("run --token '@V@ x' -q", "run --token @R@ -q"),
    ("curl -u admin:@V@ https://example.com/x", "curl -u admin:@R@ https://example.com/x"),
    ("curl --user admin:@V@ https://example.com/x", "curl --user admin:@R@ https://example.com/x"),
    ("mysql --user=root --password=@V@ db", "mysql --user=root --password=@R@ db"),
    ('curl -H "X-Api-Key: @V@" https://x', 'curl -H "X-Api-Key: @R@" https://x'),
    (
        "curl -H 'Authorization: Bearer @V@' https://x",
        "curl -H 'Authorization: Bearer @R@' https://x",
    ),
    (
        'curl -H "Authorization: Basic @B@" -H "Accept: */*" https://x',
        'curl -H "Authorization: Basic @R@" -H "Accept: */*" https://x',
    ),
    (
        'curl -d "user=ada&password=@V@&x=1" https://x',
        'curl -d "user=ada&password=@R@&x=1" https://x',
    ),
    ('curl -d \'{"password":"@V@"}\' https://x', 'curl -d \'{"password":"@R@"}\' https://x'),
    (
        "curl --cookie 'sid=@V@; theme=dark' https://x",
        "curl --cookie 'sid=@R@; theme=@R@' https://x",
    ),
    # HTTP headers
    ("Authorization: Basic @B@", "Authorization: Basic @R@"),
    ("Authorization: Bearer @V@", "Authorization: Bearer @R@"),
    ("authorization: bearer @V@", "authorization: bearer @R@"),
    (DIGEST, "Authorization: Digest @R@"),
    ("Authorization: Negotiate @B@", "Authorization: Negotiate @R@"),
    ("Authorization: NTLM @B@", "Authorization: NTLM @R@"),
    ("Authorization: Token @V@", "Authorization: Token @R@"),
    ("Authorization: ApiKey @V@", "Authorization: ApiKey @R@"),
    (
        "Authorization: AWS4-HMAC-SHA256 Credential=@AWS@/20260101/us-east-1/s3/aws4_request, "
        "SignedHeaders=host, Signature=@V@",
        "Authorization: AWS4-HMAC-SHA256 @R@",
    ),
    ("Proxy-Authorization: Basic @B@", "Proxy-Authorization: Basic @R@"),
    ("Authorization: @V@", "Authorization: @R@"),
    ("Authorization Bearer @V@", "Authorization Bearer @R@"),
    ("> Authorization: Bearer @V@", "> Authorization: Bearer @R@"),
    ("X-Auth-Token: @V@", "X-Auth-Token: @R@"),
    ("X-Amz-Security-Token: @V@", "X-Amz-Security-Token: @R@"),
    ("X-CSRF-Token: @V@", "X-CSRF-Token: @R@"),
    ("Cookie: sessionid=@V@; csrftoken=@W@", "Cookie: sessionid=@R@; csrftoken=@R@"),
    ('Cookie: a="x y"; b=@V@', "Cookie: a=@R@; b=@R@"),
    ("> Cookie: a=@V@", "> Cookie: a=@R@"),
    (
        "Set-Cookie: sid=@V@; Path=/; HttpOnly; Secure; SameSite=Lax",
        "Set-Cookie: sid=@R@; Path=/; HttpOnly; Secure; SameSite=Lax",
    ),
    (
        "Set-Cookie: sid=@V@; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Max-Age=60",
        "Set-Cookie: sid=@R@; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Max-Age=60",
    ),
    (HTTP, HTTP_OUT),
    (
        "INFO headers={'Authorization': 'Bearer @V@', 'Accept': '*/*'}",
        "INFO headers={'Authorization': 'Bearer @R@', 'Accept': '*/*'}",
    ),
    # token shapes
    ("key @SK@ ok", "key @R@ ok"),
    ("use @GH@, then run it", "use @R@, then run it"),
    ("id @AWS@ here", "id @R@ here"),
    ("slack @SLACK@ bot", "slack @R@ bot"),
    ("session @JWT@ expires", "session @R@ expires"),
    ("charge with @STRIPE@ today", "charge with @R@ today"),
    ("maps key @GOOGLE@ done", "maps key @R@ done"),
    ("key below\n@PEM@\nafter", "key below\n@R@\nafter"),
    ("Bearer @V@", "Bearer @R@"),
    # a whole pasted request
    (
        "curl -X POST https://api.example.com/v1 -H 'Authorization: Bearer @V@' "
        '-H \'Cookie: sid=@W@\' -d \'{"token":"@V@","name":"x"}\'',
        "curl -X POST https://api.example.com/v1 -H 'Authorization: Bearer @R@' "
        '-H \'Cookie: sid=@R@\' -d \'{"token":"@R@","name":"x"}\'',
    ),
    ("PASSWORD=${PASSWORD:-@V@}", "PASSWORD=${PASSWORD:-@R@}"),
    ("PASSWORD=${PASSWORD:=@V@}", "PASSWORD=${PASSWORD:=@R@}"),
    ("PASSWORD=${PASSWORD-@V@}", "PASSWORD=${PASSWORD-@R@}"),
    ('PASSWORD="${PASSWORD:-@V@}"', 'PASSWORD="${PASSWORD:-@R@}"'),
    ("      - DB_PASSWORD=${DB_PASSWORD:-@V@}", "      - DB_PASSWORD=${DB_PASSWORD:-@R@}"),
    (
        "export API_TOKEN=${API_TOKEN:-@V@} DB_PASSWORD=${DB_PASSWORD:=@W@}",
        "export API_TOKEN=${API_TOKEN:-@R@} DB_PASSWORD=${DB_PASSWORD:=@R@}",
    ),
    ("Authorization: Custom @V@", "Authorization: Custom @R@"),
    ("Proxy-Authorization: Custom @V@", "Proxy-Authorization: Custom @R@"),
    (
        "curl -H 'Authorization: Custom @V@' https://example.com",
        "curl -H 'Authorization: Custom @R@' https://example.com",
    ),
    (
        'curl -H "Proxy-Authorization: Other @V@" https://example.com',
        'curl -H "Proxy-Authorization: Other @R@" https://example.com',
    ),
    (
        '{"Authorization":"Custom @V@","Proxy-Authorization":"Other @W@"}',
        '{"Authorization":"Custom @R@","Proxy-Authorization":"Other @R@"}',
    ),
    ("sshpass -p @V@ ssh host", "sshpass -p @R@ ssh host"),
    ("sshpass -p@V@ ssh host", "sshpass -p@R@ ssh host"),
    ("sshpass -p @V@ ssh -p 22 host", "sshpass -p @R@ ssh -p 22 host"),
    ("sshpass -v -p @V@ scp a.txt host:/tmp", "sshpass -v -p @R@ scp a.txt host:/tmp"),
    ("sshpass -vp @V@ ssh host", "sshpass -vp @R@ ssh host"),
    ("sshpass -p \\\n  @V@ ssh host", "sshpass -p \\\n  @R@ ssh host"),
    ("sshpass -p \\\n  \\\n  @V@ ssh host", "sshpass -p \\\n  \\\n  @R@ ssh host"),
    ("sshpass -p ${SSHPASS:-@V@} ssh host", "sshpass -p ${SSHPASS:-@R@} ssh host"),
    ('sshpass -p "${SSHPASS:=@V@}" ssh host', 'sshpass -p "${SSHPASS:=@R@}" ssh host'),
    ("docker login -p ${REGV:-@V@} host", "docker login -p ${REGV:-@R@} host"),
    ("sshpass -v \\\n  -p @V@ ssh host", "sshpass -v \\\n  -p @R@ ssh host"),
    ("sshpass -vvp@V@ ssh host", "sshpass -vvp@R@ ssh host"),
    ("PASSWORD=${PASSWORD:-$PREFIX-@V@}", "PASSWORD=${PASSWORD:-@R@}"),
    # two and three credentials on one line, in every form, in every order
    ("Authorization: Bearer @V@, X-Api-Key: @W@", "Authorization: Bearer @R@, X-Api-Key: @R@"),
    ("Authorization: Bearer @V@ X-Api-Key: @W@", "Authorization: Bearer @R@ X-Api-Key: @R@"),
    ("api_key=@V@ Authorization: Bearer @W@", "api_key=@R@ Authorization: Bearer @R@"),
    (
        "Authorization: Bearer @V@, Authorization: Basic @W@, api_key=@B@",
        "Authorization: Bearer @R@, Authorization: Basic @R@, api_key=@R@",
    ),
    (
        '{"msg":"Authorization: Bearer @V@, X-Api-Key: @W@"}',
        '{"msg":"Authorization: Bearer @R@, X-Api-Key: @R@"}',
    ),
    (
        '{"msg":"Authorization: Bearer @V@, X-Api-Key: @W@, password: @B@","n":1}',
        '{"msg":"Authorization: Bearer @R@, X-Api-Key: @R@, password: @R@","n":1}',
    ),
    (
        "curl -H 'Authorization: Bearer @V@' -H 'X-Api-Key: @W@' https://example.com",
        "curl -H 'Authorization: Bearer @R@' -H 'X-Api-Key: @R@' https://example.com",
    ),
    (
        'curl -H "X-Api-Key: @V@" -H "Authorization: Bearer @W@" -H "Cookie: sid=@B@" https://example.com',
        'curl -H "X-Api-Key: @R@" -H "Authorization: Bearer @R@" -H "Cookie: sid=@R@" https://example.com',
    ),
    (
        "2026-11-28 INFO req Authorization: Bearer @V@ X-Api-Key: @W@ done",
        "2026-11-28 INFO req Authorization: Bearer @R@ X-Api-Key: @R@ done",
    ),
    ("Cookie: sid=@V@; Authorization: Basic @W@", "Cookie: sid=@R@; Authorization: Basic @R@"),
    ("Cookie: sid=@V@ api_key=@W@", "Cookie: sid=@R@ api_key=@R@"),
    ("Authorization: @V@ api_key=@W@", "Authorization: @R@ api_key=@R@"),
    (
        "Authorization: @V@ Authorization: Bearer @W@",
        "Authorization: @R@ Authorization: Bearer @R@",
    ),
    ("--token @V@, Authorization: Bearer @W@", "--token @R@, Authorization: Bearer @R@"),
    (
        '{"msg":"--token @V@, Authorization: Bearer @W@"}',
        '{"msg":"--token @R@, Authorization: Bearer @R@"}',
    ),
    # a line break written as an escape inside a JSON string ends a value
    (
        '{"m":"Authorization: Bearer @V@\\nX-Api-Key: @W@"}',
        '{"m":"Authorization: Bearer @R@\\nX-Api-Key: @R@"}',
    ),
    (
        '{"m":"Cookie: sid=@V@\\nAuthorization: Basic @W@\\n--password @B@"}',
        '{"m":"Cookie: sid=@R@\\nAuthorization: Basic @R@\\n--password @R@"}',
    ),
    ('{"m":"password=@V@\\\\newsecret"}', '{"m":"password=@R@"}'),
    ('{"m":"password=@V@\\\\\\\\nX"}', '{"m":"password=@R@"}'),
    (
        '{"m":"password: null\\nX-Api-Key: @V@"}',
        '{"m":"password: null\\nX-Api-Key: @R@"}',
    ),
    # an escaped line break ends a value in plain text, in a JSON string and in nested JSON
    ("Authorization: Bearer @V@\\nX-Api-Key: @W@", "Authorization: Bearer @R@\\nX-Api-Key: @R@"),
    (
        "Authorization: Bearer @V@\\r\\nX-Api-Key: @W@",
        "Authorization: Bearer @R@\\r\\nX-Api-Key: @R@",
    ),
    (
        "Authorization: Bearer @V@\\nX-Api-Key: @W@\\nCookie: sid=@B@",
        "Authorization: Bearer @R@\\nX-Api-Key: @R@\\nCookie: sid=@R@",
    ),
    (
        "Authorization: Bearer @V@\\r\\nX-Api-Key: @W@\\r\\nCookie: sid=@B@",
        "Authorization: Bearer @R@\\r\\nX-Api-Key: @R@\\r\\nCookie: sid=@R@",
    ),
    (
        '{"m":"Authorization: Bearer @V@\\nX-Api-Key: @W@\\nCookie: sid=@B@"}',
        '{"m":"Authorization: Bearer @R@\\nX-Api-Key: @R@\\nCookie: sid=@R@"}',
    ),
    (
        '{"m":"{\\"m\\":\\"Authorization: Bearer @V@\\\\nX-Api-Key: @W@\\"}"}',
        '{"m":"{\\"m\\":\\"Authorization: Bearer @R@\\\\nX-Api-Key: @R@\\"}"}',
    ),
    (
        '{"m":"{\\"m\\":\\"Authorization: Bearer @V@\\\\r\\\\nX-Api-Key: @W@'
        '\\\\nCookie: sid=@B@\\"}"}',
        '{"m":"{\\"m\\":\\"Authorization: Bearer @R@\\\\r\\\\nX-Api-Key: @R@'
        '\\\\nCookie: sid=@R@\\"}"}',
    ),
    ("Authorization: Bearer @V@\\nX-Api-Key : @W@", "Authorization: Bearer @R@\\nX-Api-Key : @R@"),
    (
        '{"m":"Authorization: Bearer @V@\\nX-Api-Key:\\t@W@"}',
        '{"m":"Authorization: Bearer @R@\\nX-Api-Key:@R@"}',
    ),
    ('{"m":"Authorization:\\t@V@"}', '{"m":"Authorization:\\t@R@"}'),
    ("password=@V@\\nuser=bob", "password=@R@\\nuser=bob"),
    ("password=@V@\\newsecret", "password=@R@"),
    # connection strings, a brace-delimited value is a literal whole, semicolons and doubled
    # braces inside
    ("Server=db;Password={@V@;@W@};Database=app", "Server=db;Password=@R@;Database=app"),
    ("Server=db;Pwd={@V@};Database=app", "Server=db;Pwd=@R@;Database=app"),
    ("Server=db;Pwd={ab}}@V@;x};Database=app", "Server=db;Pwd=@R@;Database=app"),
    (
        "Driver={ODBC Driver 18};Server=db;UID=sa;PWD={@V@;@W@}",
        "Driver={ODBC Driver 18};Server=db;UID=sa;PWD=@R@",
    ),
    (
        "Data Source=db;User Id=sa;Password={@V@;@W@};Encrypt=true",
        "Data Source=db;User Id=sa;Password=@R@;Encrypt=true",
    ),
    (
        "jdbc:sqlserver://h:1433;user=sa;password={@V@;@W@};encrypt=true",
        "jdbc:sqlserver://h:1433;user=sa;password=@R@;encrypt=true",
    ),
    ("Password={@V@;@W@};Database=app;Pwd={@V@}", "Password=@R@;Database=app;Pwd=@R@"),
    ("Server=db;Password={@V@\n@W@};Database=app", "Server=db;Password=@R@;Database=app"),
    ("Password={@V@;@W@} ;Database=app", "Password=@R@ ;Database=app"),
    ("Server=db;Password={@V@;\n@W@};Database=app", "Server=db;Password=@R@;Database=app"),
    (
        "Server=db;Password={@V@;@W@};Token=@GH@;Database=app",
        "Server=db;Password=@R@;Token=@R@;Database=app",
    ),
    (
        '{"conn":"Server=db;Password={@V@;@W@};Database=app","n":1}',
        '{"conn":"Server=db;Password=@R@;Database=app","n":1}',
    ),
    (
        'conn = "Server=db;Password={@V@;@W@};Database=app"',
        'conn = "Server=db;Password=@R@;Database=app"',
    ),
]

# Text that only looks like a secret, and comes back as it went in.
PLAIN = [
    'f"password={password1}; server={host}"',
    'f"x={x}; password={credentials[0]}; y={y}"',
    'f"x={x}; password={userPassword}; y={y}"',
    "Server=db;Password={dbPassword};Database=app",
    "Server=db;Password={password};Database=app",
    "Server=db;Pwd={db_password};Database=app",
    "Server=db;Password={PASSWORD};Database=app",
    "Server=db;Password={self.password};Database=app",
    "Server=db;Password=${DB_PASSWORD};Database=app",
    "Server=db;Password={{ db_password }};Database=app",
    "Driver={ODBC Driver 18};Server=db;Database=app",
    "password={password}",
    "the password_hint docs say pick a long phrase",
    "Cookie: is a header",
    "the cookie banner asks first",
    "set cookie policy: strict",
    "Authorization: required for this endpoint",
    "Authorization: Basic",
    "https://example.com/path",
    "https://user@example.com/path",
    "mail ada@example.com about it",
    "ssh://git@host/repo",
    "git" + "@" + "github.com" + chr(58) + "org/repo.git",
    "postgresql://user@host/db",
    "see http://host:8080/x and ssh://git@host:22/repo",
    "token = get_token()",
    "password = getpass.getpass()",
    'api_key = os.environ["API_KEY"]',
    "secret = secrets.token_hex(16)",
    "const token = process.env.TOKEN;",
    "token_count=4096",
    "auth_enabled = True",
    "max_tokens: 4096",
    "def login(user, password: str):",
    "password: str",
    "export TOKEN=$TOKEN",
    "password: ${DB_PASSWORD}",
    "token: {{ vault_token }}",
    "password: <your-password>",
    "password: ********",
    "password: [redacted]",
    "Cookie: a=[redacted]; b=[redacted]",
    '{"password":"[redacted]","token":"[redacted]"}',
    "docker login -u ada --password-stdin",
    "docker run -u 1000:1000 image",
    "auth: none",
    "OAuth: enabled",
    "3 tokens: fine",
    "author: Ada",
    "authors: ada, bob",
    "a secret plan, nothing more",
    "--password",
    "## Passwords\n\nUse a password manager.",
    "risk-assessment-framework and task-management-board",
    "tokenizer: bpe",
    "secretName: db-credentials",
    "password_file: /etc/app/pw",
    "Server=db;User Id=sa;Encrypt=true",
    "See https://example.com/docs/token-auth for details",
    'headers = {"Content-Type": "application/json"}',
    'requests.get(url, headers={"Authorization": "Bearer " + token})',
    'print("token:", token)',
    'if token == "abc":',
    "if (!token) return;",
    "Bearer tokens are sent in the header",
    "use the bearer token here",
    '{"name": "value", "count": 3}',
    '{"token_count": 4096, "max_tokens": 100}',
    "localhost:3000/auth/callback",
    "password reset email sent",
    "set password reset email",
    "mysql -p",
    "class Password:",
    "class TokenBucket:",
    "except TokenExpired:",
    "if user.password == password:",
    "for password in passwords:",
    "match token:",
    "token = token.replace('Bearer ', '')",
    'auth.replace("Bearer ", "")',
    "authHeader.replace(/^Bearer /, '')",
    "self.password = password",
    "this.token = token;",
    "Client(api_key=api_key)",
    "--token TOKEN       API token",
    "--password PASSWORD   the password to use",
    "status code=404 key=value",
    "<title>Password reset</title>",
    "https://user@example.com/x",
    "https://very-long-username-for-ci@example.com/x",
    f"src/tabstop/core/secrets.py{C}12: AssertionError",
    f"tests/test_token.py{C}42: in test_x",
    "auth.go:42: token expired",
    f"password.py{C}7:1: E501 line too long",
    "token_test.go:42: expected 1",
    "at login (/app/auth.js:42:10)",
    f"vim src/token.py{C}12",
    "secrets.yaml: no such file",
    "tests/test_auth.py::test_login PASSED",
    'curl -H "Authorization: Bearer $TOKEN" https://example.com',
    "headers = {'Authorization': f'Bearer {token}'}",
    "Authorization: Bearer <token>",
    "const token = await getToken();",
    "const token = new Token();",
    "const token = req.headers.authorization?.split(' ')[1];",
    "let password = rpassword::read_password()?;",
    "if password:",
    "while not token:",
    "token_id: 42",
    "aws_access_key_id = AKIDEXAMPLE1",
    "ACCESS_TOKEN_EXPIRE_MINUTES = 30",
    "id-token: write",
    "secrets: inherit",
    'WWW-Authenticate: Bearer realm="example"',
    "#4 Auth: token refresh (see PR)",
    "WHERE password = $1",
    "logger.info(f'token={token[:4]}')",
    "bypass: enabled",
    "compass=north",
    "primary_key=id",
    "cache_key=abc",
    "pass: 12, fail: 0",
    "all tests pass: 12",
    "pass=5 fail=0",
    "pass: ok",
    "token: $TOKEN",
    'fields = ["password", "email"]',
    "token = tokens[0]",
    "token = []",
    "TOKEN=$(cat token.txt)",
    "Bearer certificates are required.",
    "    password: str",
    "    password: Optional[str] = None",
    "token: ${{ secrets.GITHUB_TOKEN }}",
    "let token: &str = get_token();",
    "api_key = os.getenv('KEY')",
    "curl -H 'Accept: */*' https://example.com",
    'password: ""',
    "PASSWORD=${PASSWORD}",
    "PASSWORD=$PASSWORD",
    "PASSWORD=${PASSWORD:-}",
    "PASSWORD=${PASSWORD:-$OTHER}",
    "PASSWORD=${PASSWORD:?must be set}",
    "Authorization: Custom",
    "Authorization: not required",
    "Authorization: required",
    "Authorization: is required",
    "PASSWORD=${PASSWORD:-$(cat /run/secrets/pass)}",
    "sshpass -ve ssh host",
    "sshpass -p ${SSHPASS} ssh host",
    "sshpass -p ${SSHPASS:-$OTHER} ssh host",
    "Authorization: Basic",
    "sshpass -f pass.txt ssh host",
    "sshpass -e ssh host",
    "sshpass -p $SSHPASS ssh host",
    "ssh -p 22 host",
    "password=password",
    "f(password=password)",
    "password=true",
    "password=false",
    "password: null",
    "password=none",
    "Authorization: required, see X-Request-Id: 42",
    "Authorization: Bearer <token>, X-Trace-Id: 7",
    "curl -H 'Accept: */*' -H 'X-Request-Id: 7' https://example.com",
    '{"m":"line one\\nline two token_count: 3"}',
    '{"m":"Authorization: not required\\nAccept: */*"}',
    "C:\\new\\token.txt",
    "C:\\new\\folder\\notes.txt",
    "opened C:\\new\\a.txt\\nthen C:\\next\\b.txt",
    "Authorization: required\\nAccept: */*",
    '{"m":"{\\"m\\":\\"opened C:\\\\new\\\\x.txt\\\\nAccept: */*\\"}"}',
]


class Corpus(unittest.TestCase):
    def test_every_paste_is_masked_exactly(self):
        for case_raw, case_want in CASES:
            raw, want = fill(case_raw), fill(case_want)
            with self.subTest(raw=raw):
                got = secrets.mask(raw)
                self.assertEqual(got, want)
                for value in VALUES:
                    self.assertNotIn(value, got)

    def test_guard_a_value_equal_to_its_key_stays_visible_by_decision(self):
        # Declined audit finding. `f(password=password)` is the everyday keyword pass-through in
        # Python, and masking it would mangle code that holds no secret.
        for raw in ("password=password", "f(password=password)", "token=token", "secret: secret"):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)

    def test_guard_language_literals_stay_visible_by_decision(self):
        # Declined audit finding. true, false, none and null after a credential key are language
        # literals, so a setting like `password: null` must read as written.
        for word in ("true", "false", "none", "null"):
            for raw in (f"password={word}", f"password: {word}", f'{{"password":"{word}"}}'):
                with self.subTest(raw=raw):
                    self.assertEqual(secrets.mask(raw), raw)

    def test_shell_fallbacks_mask_only_the_literal_and_stay_stable(self):
        for raw in ("A_PASSWORD=${A_PASSWORD:-@V@}", 'x="${A_TOKEN:=@V@}"'):
            once = secrets.mask(fill(raw))
            self.assertNotIn(fill("@V@"), once)
            self.assertIn("${A_", once)
            self.assertEqual(secrets.mask(once), once)

    def test_sshpass_options_after_the_command_are_not_read(self):
        self.assertEqual(
            secrets.mask("sshpass -p $PW ssh -p @V@x host".replace("@V@x", "2222")),
            "sshpass -p $PW ssh -p 2222 host",
        )

    def test_masking_twice_changes_nothing(self):
        for raw, _ in CASES:
            once = secrets.mask(fill(raw))
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(once), once)
                self.assertFalse(secrets.has_secret(once))

    def test_has_secret_agrees_with_mask(self):
        for case_raw, _ in CASES:
            raw = fill(case_raw)
            if raw.endswith(
                "=\nNext steps"
            ):  # a key with nothing after it gets the marker, no secret
                self.assertFalse(secrets.has_secret(raw))
                continue
            with self.subTest(raw=raw):
                self.assertEqual(secrets.has_secret(raw), secrets.mask(raw) != raw)
                self.assertEqual(secrets.hide_secret(raw), secrets.REDACTED)
        for raw in PLAIN:
            with self.subTest(raw=raw):
                self.assertFalse(secrets.has_secret(raw))

    def test_lookalikes_stay_unchanged(self):
        for raw in PLAIN:
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)
                self.assertEqual(secrets.hide_secret(raw), raw)

    def test_a_heading_keeps_the_paragraph_under_it(self):
        text = "Password:\n  Use a password manager."
        self.assertEqual(secrets.mask(text), "Password:[redacted]\n  Use a password manager.")
        self.assertFalse(secrets.has_secret(text))

    def assert_linear(self, work, unit, times):
        """Four times the text takes about four times as long. Quadratic work would take sixteen.

        The two sizes are timed on the same machine at the same moment, so a slow or busy machine
        does not fail it as a fixed number of seconds would.
        """
        import time

        def best(text):
            taken = []
            for _ in range(3):
                begun = time.perf_counter()
                work(text)
                taken.append(time.perf_counter() - begun)
            return min(taken)

        small, big = best(unit * times), best(unit * times * 4)
        self.assertLess(big, small * 9 + 0.05, unit[:20])

    def test_long_lines_are_scanned_in_linear_time(self):
        def scan(text):
            secrets.mask(text)
            secrets.has_secret(text)

        for unit, times in (
            ("token ", 12500),
            ("token=", 6000),
            ("token: [ ", 2500),
            ('password="', 3500),
        ):
            self.assert_linear(scan, unit, times)

    def test_a_long_line_with_many_keys_is_scanned_in_linear_time(self):
        for unit in (
            "function f(a){var token=a.get('t');return g(token)}",
            "token=getToken(a,b);var x=1;",
            "-p x ",
            "password=a ",
        ):
            self.assert_linear(secrets.mask, unit, 25000 // len(unit))
        self.assert_linear(lambda text: secrets.mask("token=" + text), ")", 25000)

    def test_every_pair_and_triple_of_credentials_on_one_line_is_masked(self):
        # Lesson 10. A reader may not skip past text it did not mask or prove safe, so a credential
        # after another one is still hidden, whatever the first one is and however the line is
        # wrapped.
        import itertools
        import json

        values = [fill("@V@"), fill("@W@"), fill("@B@")]
        forms = {
            "bearer": "Authorization: Bearer {}",
            "basic": "Authorization: Basic {}",
            "token": "Authorization: Token {}",
            "raw": "Authorization: {}",
            "apikey": "X-Api-Key: {}",
            "env": "api_key={}",
            "yaml": "password: {}",
            "cookie": "Cookie: sid={}",
            "setcookie": "Set-Cookie: sid={}; Path=/",
            "flag": "--token {}",
            "flageq": "--password={}",
        }
        wraps = {
            "space": " ".join,
            "comma": ", ".join,
            "semi": "; ".join,
            "lines": "\n".join,
            "log": lambda parts: "2026-11-28 INFO req " + " ".join(parts) + " done",
            "curl": lambda parts: (
                "curl " + " ".join(f"-H '{p}'" for p in parts) + " https://example.com"
            ),
            "json": lambda parts: json.dumps({"msg": ", ".join(parts)}, separators=(",", ":")),
            "jsonlines": lambda parts: json.dumps({"msg": "\n".join(parts)}, separators=(",", ":")),
            "jsonlist": lambda parts: json.dumps({"h": parts}, separators=(",", ":")),
        }
        for size in (2, 3):
            for number, combo in enumerate(itertools.product(forms, repeat=size)):
                if size == 3 and number % 3:  # a third of the triples keeps the run short
                    continue
                parts = [forms[name].format(values[at]) for at, name in enumerate(combo)]
                for wrap, build in wraps.items():
                    if wrap == "curl" and any(name in ("flag", "flageq") for name in combo):
                        continue  # a flag is not a header, so -H '--token x' is not a command
                    raw = build(parts)
                    got = secrets.mask(raw)
                    for value in values[:size]:
                        self.assertNotIn(value, got, (wrap, combo))
                    self.assertEqual(secrets.mask(got), got, (wrap, combo))

    def test_the_corpus_is_big_enough(self):
        self.assertGreaterEqual(len(CASES), 80)
        self.assertGreaterEqual(len(PLAIN), 30)

    def test_the_note_cleaners_hide_every_value(self):
        for case_raw, _ in CASES:
            raw = fill(case_raw)
            for profile in ("FULL", "NOTE", "LABEL"):
                with self.subTest(raw=raw, profile=profile):
                    out = textclean.clean(raw, profile)
                    for value in VALUES:
                        self.assertNotIn(value, out)

    def test_a_pasted_block_masks_every_line(self):
        block = "\n".join(fill(raw) for raw, _ in CASES if "\n" not in raw)
        got = secrets.mask(block)
        for value in VALUES:
            self.assertNotIn(value, got)
        self.assertEqual(secrets.mask(got), got)


if __name__ == "__main__":
    unittest.main()

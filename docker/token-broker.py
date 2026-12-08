"""Short-lived GitHub and Linear tokens for the bot, minted from app credentials only this sidecar holds.

GitHub: every REFRESH seconds the GitHub App installation token goes to the gh hosts file on the shared
volume, so `gh` and git (through `gh auth git-credential`) in the Ratchet container act as the app.
Linear: Hermes reaches the Linear MCP server through http://127.0.0.1:PORT/linear/mcp; this proxy adds a
client_credentials app token and mints a new one when it nears expiry or Linear answers 401.
Ratchet trackers: for each project in AI_DEV_CREDENTIAL_PROJECTS the same tokens are kept in
~/.config/ai-dev/credentials/PROJECT/github-token and linear-token.
GitHub Packages: GH_PACKAGES_TOKEN (a classic PAT with read:packages; app tokens are refused by the Maven
registry) goes to ~/.m2/settings.xml as server `github` for the builder container.
MySQL: http://127.0.0.1:PORT/mysql/mcp reaches the MySQL MCP sidecar with its bearer key (MYSQL_MCP_KEY).
RabbitMQ: http://127.0.0.1:PORT/rabbitmq/api/... reaches the management API of RMQ_URL as RMQ_USER.
Snowflake: http://127.0.0.1:PORT/snowflake/mcp reaches the managed MCP server with the PAT added, so every
Hermes profile can use it without the PAT in its environment.
Login APIs: for each NAME in LOGIN_ROUTES, http://127.0.0.1:PORT/NAME/... reaches NAME_URL signed in as
NAME_USER. The sidecar posts {"username", "password"} plus the JSON object NAME_LOGIN_BODY to NAME_LOGIN_PATH
(default /api/auth/login), keeps the JWT from field NAME_TOKEN_FIELD (default token) and logs in again on a 401.
Second cluster: CLUSTER_TOKEN (a service account token of another cluster) goes to CLUSTER_TOKEN_FILE, which a
second kubeconfig context can read.
"""
import base64
import http.client
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape

PORT = int(os.environ.get("TOKEN_BROKER_PORT", "8002"))
REFRESH = int(os.environ.get("GITHUB_TOKEN_REFRESH_SECONDS", "1500"))
GH_HOSTS = os.path.join(os.environ.get("GH_CONFIG_DIR", "/opt/data/.config/gh"), "hosts.yml")
CREDENTIALS = os.environ.get("AI_DEV_CREDENTIALS", "/opt/data/.config/ai-dev/credentials")
PROJECTS = os.environ.get("AI_DEV_CREDENTIAL_PROJECTS", "").split()
LINEAR_UPSTREAM = "mcp.linear.app"
SNOWFLAKE_UPSTREAM = os.environ.get("SNOWFLAKE_MCP_HOST", "")
SNOWFLAKE_PATH = os.environ.get("SNOWFLAKE_MCP_PATH", "")
LINEAR_SCOPES = "read,write,issues:create,comments:create,app:assignable,app:mentionable"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "authorization", "content-length"}


def log(message):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} token-broker {message}", flush=True)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def github_jwt():
    now = int(time.time())
    head = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = b64url(json.dumps({"iat": now - 60, "exp": now + 540,
                              "iss": os.environ["GITHUB_APP_CLIENT_ID"]}).encode())
    fd, key = tempfile.mkstemp()
    try:
        os.write(fd, os.environ["GITHUB_APP_PRIVATE_KEY"].encode())
        os.close(fd)
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key], input=head + b"." + body,
                             capture_output=True, check=True).stdout
    finally:
        os.remove(key)
    return (head + b"." + body + b"." + b64url(sig)).decode()


def github_api(path, token, method="GET", scheme="Bearer"):
    request = urllib.request.Request("https://api.github.com" + path, method=method, headers={
        "Authorization": f"{scheme} {token}", "Accept": "application/vnd.github+json",
        "User-Agent": "ratchet-token-broker"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def write_private(path, content):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(content)
    os.replace(tmp, path)


def write_project_credential(name, content):
    for project in PROJECTS:
        write_private(os.path.join(CREDENTIALS, project, name), content + "\n")


def refresh_github():
    jwt = github_jwt()
    installation = github_api("/app/installations", jwt)[0]["id"]
    token = github_api(f"/app/installations/{installation}/access_tokens", jwt, "POST")
    write_private(GH_HOSTS, "github.com:\n"
                            f"    oauth_token: {token['token']}\n"
                            "    git_protocol: https\n"
                            f"    user: {os.environ['GITHUB_APP_SLUG']}[bot]\n")
    write_project_credential("github-token", token["token"])
    log(f"github installation token refreshed, expires {token['expires_at']}")


def github_loop():
    while True:
        try:
            refresh_github()
            time.sleep(REFRESH)
        except Exception as error:  # keep the last token; retry soon
            log(f"github refresh failed: {error!r}")
            time.sleep(60)


class LinearToken:
    def __init__(self):
        self.lock = threading.Lock()
        self.value = None
        self.expires = 0

    def get(self, force=False):
        with self.lock:
            if force or not self.value or time.time() > self.expires - 86400:
                data = urllib.parse.urlencode({
                    "grant_type": "client_credentials", "scope": LINEAR_SCOPES,
                    "client_id": os.environ["LINEAR_CLIENT_ID"],
                    "client_secret": os.environ["LINEAR_CLIENT_SECRET"]}).encode()
                request = urllib.request.Request("https://api.linear.app/oauth/token", data=data,
                                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    token = json.load(response)
                self.value = token["access_token"]
                self.expires = time.time() + int(token.get("expires_in", 2592000))
                write_project_credential("linear-token", "Bearer " + self.value)
                log(f"linear app token minted, expires in {int(token.get('expires_in', 0)) // 3600} h")
            return self.value


LINEAR = LinearToken()


class LoginToken:
    """JWT of a login API, from a POST of NAME_USER and NAME_PASSWORD to NAME_URL + NAME_LOGIN_PATH."""

    def __init__(self, name):
        self.name = name
        self.prefix = name.upper().replace("-", "_") + "_"
        self.lock = threading.Lock()
        self.value = None

    def env(self, key, default=None):
        return os.environ.get(self.prefix + key, default)

    def get(self, force=False):
        with self.lock:
            if force or not self.value:
                body = {"username": self.env("USER"), "password": self.env("PASSWORD")}
                body.update(json.loads(self.env("LOGIN_BODY") or "{}"))
                request = urllib.request.Request(self.env("URL") + self.env("LOGIN_PATH", "/api/auth/login"),
                                                 data=json.dumps(body).encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    self.value = json.load(response)[self.env("TOKEN_FIELD", "token")]
                log(f"{self.name} token issued")
            return self.value


LOGINS = {name: LoginToken(name) for name in os.environ.get("LOGIN_ROUTES", "").split()}


def linear_loop():
    while True:
        try:
            LINEAR.get()
        except Exception as error:  # the proxy retries on its next request
            log(f"linear refresh failed: {error!r}")
        time.sleep(21600)


class Proxy(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log("proxy " + fmt % args)

    def route(self):
        """(host, upstream path, auth headers for attempt) for this request, or None."""
        if self.path.startswith("/linear/"):
            return (LINEAR_UPSTREAM, self.path[len("/linear"):],
                    lambda attempt: {"Authorization": "Bearer " + LINEAR.get(force=attempt == 1)})
        if self.path.split("?")[0] == "/mysql/mcp" and os.environ.get("MYSQL_MCP_KEY"):
            return ("http://127.0.0.1:" + os.environ.get("MYSQL_MCP_PORT", "8005"), "/mcp" + self.path[len("/mysql/mcp"):],
                    lambda attempt: {"Authorization": "Bearer " + os.environ["MYSQL_MCP_KEY"]})
        name = self.path.split("/")[1] if self.path.count("/") > 1 else ""
        login = LOGINS.get(name)
        if login and login.env("URL") and login.env("PASSWORD"):
            return (login.env("URL"), self.path[len(name) + 1:],
                    lambda attempt: {"Authorization": "Bearer " + login.get(force=attempt == 1)})
        if self.path.startswith("/rabbitmq/") and os.environ.get("RMQ_URL") and os.environ.get("RMQ_PASSWORD"):
            basic = base64.b64encode(f"{os.environ['RMQ_USER']}:{os.environ['RMQ_PASSWORD']}".encode()).decode()
            return (os.environ["RMQ_URL"], self.path[len("/rabbitmq"):],
                    lambda attempt: {"Authorization": "Basic " + basic})
        if self.path.split("?")[0] == "/snowflake/mcp" and SNOWFLAKE_UPSTREAM:
            query = self.path[len("/snowflake/mcp"):]
            return (SNOWFLAKE_UPSTREAM, SNOWFLAKE_PATH + query,
                    lambda attempt: {"Authorization": "Bearer " + os.environ["SNOWFLAKE_PAT"],
                                     "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN"})
        return None

    def forward(self):
        target = self.route()
        if target is None:
            self.send_error(404)
            return
        host, path, auth = target
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        for attempt in (0, 1):
            headers.update(auth(attempt))
            if host.startswith("http://"):
                upstream = http.client.HTTPConnection(host[len("http://"):], timeout=600)
            else:
                upstream = http.client.HTTPSConnection(host.removeprefix("https://"), timeout=600)
            upstream.request(self.command, path, body=body, headers=headers)
            response = upstream.getresponse()
            if response.status != 401 or attempt == 1:
                break
            response.read()
            upstream.close()
        self.send_response(response.status, response.reason)
        for key, value in response.getheaders():
            if key.lower() not in HOP:
                self.send_header(key, value)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                chunk = response.read1(65536)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        finally:
            upstream.close()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = forward


def write_maven_settings():
    token = os.environ.get("GH_PACKAGES_TOKEN")
    if not token:
        return
    write_private(os.environ.get("MAVEN_SETTINGS", "/opt/data/.m2/settings.xml"),
                  "<settings><servers><server><id>github</id><username>x-access-token</username>"
                  f"<password>{escape(token)}</password></server></servers></settings>\n")
    log("maven settings written for GitHub Packages")


def write_cluster_token():
    token = os.environ.get("CLUSTER_TOKEN")
    if not token or not os.environ.get("CLUSTER_TOKEN_FILE"):
        return
    write_private(os.environ["CLUSTER_TOKEN_FILE"], token + "\n")
    log("second cluster token written")


def main():
    write_maven_settings()
    write_cluster_token()
    if os.environ.get("GITHUB_APP_PRIVATE_KEY"):
        threading.Thread(target=github_loop, daemon=True).start()
    if os.environ.get("LINEAR_CLIENT_SECRET"):
        LINEAR.get()
        threading.Thread(target=linear_loop, daemon=True).start()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Proxy)
    server.daemon_threads = True
    log(f"listening on 127.0.0.1:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())

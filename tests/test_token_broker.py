import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / "docker" / "token-broker.py"


def load(env=None):
    with mock.patch.dict(os.environ, env or {}):
        spec = importlib.util.spec_from_file_location("token_broker", SOURCE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def route(broker, path):
    handler = broker.Proxy.__new__(broker.Proxy)
    handler.path = path
    return handler.route()


class LoginRoute(unittest.TestCase):
    ENV = {"LOGIN_ROUTES": "admin-api", "ADMIN_API_URL": "https://admin.example.com", "ADMIN_API_USER": "bot",
           "ADMIN_API_PASSWORD": "secret"}

    def test_a_login_api_gets_the_login_token(self):
        broker = load(self.ENV)
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(broker.LOGINS["admin-api"], "get", side_effect=lambda force=False: "again" if force else "first"):
            upstream, path, auth = route(broker, "/admin-api/api/admin/domains?size=1")
            self.assertEqual("https://admin.example.com", upstream)
            self.assertEqual("/api/admin/domains?size=1", path)
            self.assertEqual({"Authorization": "Bearer first"}, auth(0))
            self.assertEqual({"Authorization": "Bearer again"}, auth(1))

    def test_the_login_posts_the_configured_body(self):
        env = dict(self.ENV, ADMIN_API_LOGIN_BODY='{"remember": true}', ADMIN_API_TOKEN_FIELD="jwt")
        broker = load(env)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(broker.urllib.request, "urlopen", return_value=response) as urlopen, \
                mock.patch.object(broker.json, "load", return_value={"jwt": "t"}):
            self.assertEqual("t", broker.LOGINS["admin-api"].get())
        request = urlopen.call_args.args[0]
        self.assertEqual("https://admin.example.com/api/auth/login", request.full_url)
        self.assertEqual({"username": "bot", "password": "secret", "remember": True},
                         broker.json.loads(request.data))

    def test_no_route_without_a_password(self):
        env = dict(self.ENV)
        env.pop("ADMIN_API_PASSWORD")
        broker = load(env)
        with mock.patch.dict(os.environ, env):
            os.environ.pop("ADMIN_API_PASSWORD", None)
            self.assertIsNone(route(broker, "/admin-api/api/admin/domains"))

    def test_an_unknown_prefix_has_no_route(self):
        broker = load(self.ENV)
        with mock.patch.dict(os.environ, self.ENV):
            self.assertIsNone(route(broker, "/other/api"))


class ClusterToken(unittest.TestCase):
    def test_the_cluster_token_is_written_private(self):
        broker = load()
        with tempfile.TemporaryDirectory() as home:
            target = os.path.join(home, ".kube", "second.token")
            with mock.patch.dict(os.environ, {"CLUSTER_TOKEN": "abc", "CLUSTER_TOKEN_FILE": target}):
                broker.write_cluster_token()
            self.assertEqual("abc\n", Path(target).read_text())
            self.assertEqual(0o600, os.stat(target).st_mode & 0o777)


if __name__ == "__main__":
    unittest.main()

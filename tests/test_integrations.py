import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from debian_manager.integrations import noip, tailscale, tunnel
from debian_manager.integrations.codex import status
from debian_manager.core import process


class IntegrationTests(unittest.TestCase):
    def test_service_failure_is_sanitized(self):
        with patch.object(process, '_run', return_value=(1, 'secret')):
            self.assertEqual(process._service('example.service'), {'available': False})

    def test_noip_requires_separate_hostnames(self):
        with patch.dict(noip.os.environ, {'DSM_NOIP_HOSTNAMES': ''}), patch.object(noip, '_service', return_value={}), patch.object(noip, '_version', return_value=None), patch.object(noip, '_public_ip') as public:
            result = noip.noip_status()
        self.assertFalse(result['hostnames_configured'])
        public.assert_not_called()

    def test_noip_compares_dns_to_public_address(self):
        with patch.dict(noip.os.environ, {'DSM_NOIP_HOSTNAMES': 'example.com'}), patch.object(noip, '_service', return_value={}), patch.object(noip, '_version', return_value='3.3.0'), patch.object(noip, '_public_ip', return_value='8.8.8.8'), patch.object(noip, '_run', return_value=(0, '8.8.8.8 STREAM example.com\n8.8.8.8 DGRAM\n')):
            result = noip.noip_status()
        self.assertEqual(result['hostnames'][0]['addresses'], ['8.8.8.8'])
        self.assertTrue(result['hostnames'][0]['matches_public_ip'])
        self.assertIsNone(result['last_update'])

    def test_tailscale_status_exposes_only_allowed_peer_fields(self):
        raw = json.dumps({'BackendState': 'Running', 'Self': {'Online': True, 'Secret': 'private'}, 'Peer': {'id': {'Online': True, 'HostName': 'peer', 'PublicKey': 'private', 'CurAddr': 'private'}}})
        with patch.object(tailscale, '_service', return_value={}), patch.object(tailscale, '_version', return_value='1.0.0'), patch.object(tailscale, '_run', return_value=(0, raw)):
            result = tailscale.tailscale_status()
        self.assertEqual(result['online_peer_count'], 1)
        self.assertEqual(result['peers'][0]['hostname'], 'peer')
        self.assertEqual(result['peers'][0]['connection'], 'direct')
        self.assertNotIn('private', json.dumps(result))

    def test_ping_rejects_options_and_sanitizes_output(self):
        with patch.object(tailscale, '_run') as run:
            self.assertFalse(tailscale.tailscale_ping('--help')['success'])
            run.assert_not_called()
        state = {'Peer': {'id': {'DNSName': 'peer.example.', 'TailscaleIPs': ['100.64.1.2']}}}
        with patch.object(tailscale, '_tailnet', return_value=state), patch.object(tailscale, '_run', return_value=(0, 'pong from hidden via DERP(TEST) in 12ms')):
            self.assertEqual(tailscale.tailscale_ping('peer.example'), {'success': True, 'latency_ms': 12.0, 'connection': 'relay'})
            self.assertFalse(tailscale.tailscale_ping('other.example')['success'])

    def test_projects_only_exposes_project_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / '.codex').mkdir()
            (root / '.codex/config.toml').write_text('secret = "hidden"\n[projects."/tmp/project"]\ntrust_level = "trusted"\n')
            with patch.object(status.Path, 'home', return_value=root):
                result = status.codex_projects()
        self.assertEqual(result, {'available': True, 'projects': [{'path': '/tmp/project', 'trust_level': 'trusted'}]})

    def test_tunnel_readiness_survives_inaccessible_client(self):
        with (patch.object(tunnel, "urlopen") as opener, patch.object(tunnel, "_version") as version,
              patch.object(tunnel.os, "access", return_value=False)):
            response = opener.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b"ready"
            self.assertEqual(tunnel.tunnel_status(), {"available": True, "ready": True})
            version.assert_not_called()

    def test_tunnel_never_returns_body(self):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, n): return b'secret token'
        with patch.object(tunnel, 'urlopen', return_value=Response()), patch.object(tunnel, '_version', return_value='0.0.21'):
            result = tunnel.tunnel_status()
        self.assertTrue(result['available'])
        self.assertFalse(result['ready'])
        self.assertNotIn('secret', json.dumps(result))

    def test_tunnel_status_distinguishes_ready_auth_and_failures(self):
        class Response:
            def __init__(self, body, status=200):
                self.body, self.status = body, status
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, n): return self.body

        cases = [
            (Response(b'ready'), True, True),
            (Response(b'ready (mcp initialize requires auth: Unauthorized)'), True, True),
            (Response(b'not ready'), True, False),
            (Response(b'ready (requires auth', 200), True, False),
            (Response(b'ready', 503), True, False),
            (HTTPError('http://localhost/', 503, 'degraded', {}, None), True, False),
            (URLError('unreachable'), False, False),
        ]
        for response, available, ready in cases:
            with self.subTest(response=response), patch.object(tunnel, 'urlopen') as opener:
                if isinstance(response, Exception):
                    opener.side_effect = response
                else:
                    opener.return_value = response
                result = tunnel.tunnel_status()
                self.assertEqual((result['available'], result['ready']), (available, ready))


if __name__ == '__main__':
    unittest.main()

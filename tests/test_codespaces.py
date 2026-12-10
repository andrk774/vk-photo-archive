"""Test the exact private Codespaces origin without creating a cloud instance."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch
import requests
from geo_web import codespaces_host,make_server

ENV={'CODESPACES':'true','CODESPACE_NAME':'test-photo-space-123','GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN':'app.github.dev'}

class CodespacesTests(unittest.TestCase):
    def test_only_configured_codespace_domain_is_accepted(self):
        with patch.dict(os.environ,ENV):
            self.assertEqual(codespaces_host(8787),'test-photo-space-123-8787.app.github.dev')
            for key,value in [('CODESPACES','false'),('CODESPACE_NAME','bad.example'),('GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN','attacker.test')]:
                with patch.dict(os.environ,{key:value}):self.assertEqual(codespaces_host(8787),'')

    def test_proxy_host_and_https_origin_keep_csrf_and_host_checks(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,ENV):
            client=Mock();cities=Mock();cities.search.return_value=[]
            server=make_server(0,client=client,cities=cities,settings_path=Path(temp)/'.env')
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{server.server_port}';host=codespaces_host(server.server_port)
            try:
                response=requests.get(base+'/api/status',headers={'Host':host},timeout=5)
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['environment'],'codespaces')
                token=response.json()['csrf']
                for authority in (host,f'127.0.0.1:{server.server_port}'):
                    accepted=requests.post(base+'/api/cities',json={'name':'demo'},headers={'Host':authority,'Origin':'https://'+host,'X-Local-Token':token},timeout=5)
                    self.assertEqual(accepted.status_code,200)
                for headers in (
                    {'Host':'other-8787.app.github.dev','Origin':'https://'+host,'X-Local-Token':token},
                    {'Host':host,'Origin':'https://other-8787.app.github.dev','X-Local-Token':token},
                    {'Host':host,'Origin':'http://'+host,'X-Local-Token':token},
                    {'Host':host,'Origin':'https://'+host},
                    {'Host':'attacker.test','X-Forwarded-Host':host,'X-Local-Token':token},
                ):
                    self.assertEqual(requests.post(base+'/api/cities',json={'name':'demo'},headers=headers,timeout=5).status_code,403)
                self.assertEqual(requests.get(base+'/.env',headers={'Host':host},timeout=5).status_code,404)
                client.call.assert_not_called()
            finally:server.shutdown();server.server_close();thread.join()

    def test_devcontainer_points_to_existing_launch_files(self):
        root=Path(__file__).resolve().parents[1]
        config=json.loads((root/'.devcontainer/devcontainer.json').read_text(encoding='utf-8'))
        self.assertEqual(config['forwardPorts'],[8787])
        self.assertIn('scripts/start_web.py',config['postStartCommand'])
        self.assertTrue((root/'scripts/start_web.py').is_file())

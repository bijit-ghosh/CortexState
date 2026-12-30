"""Local TLS fixture checks; these do not qualify an external gateway."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from cortexstate import Memory
from cortexstate.qualification import probe, main
from cortexstate.server import make_server

KEY = 'q' * 40

@unittest.skipUnless(shutil.which('openssl'), 'openssl required for local TLS fixture')
class QualificationTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.cert, cls.key = cls.root/'cert.pem', cls.root/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
                        '-keyout',str(cls.key),'-out',str(cls.cert),'-days','1',
                        '-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost'],
                       check=True, capture_output=True)
        cls.memory = Memory(cls.root/'memory.db')
        cls.server = make_server(cls.memory, {KEY:{'tenant':'team','principal':'probe',
                 'allowed_users':['alice'],'permissions':['memory:read']}}, port=0)
        cls.wrap_server(cls.server)
        cls.thread = threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.url = f'https://localhost:{cls.server.server_port}'

    @classmethod
    def wrap_server(cls, server):
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, cls.key)
        server.socket=context.wrap_socket(server.socket, server_side=True)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(); cls.tmp.cleanup()

    def test_explicit_ca_and_restricted_key_pass_four_checks(self):
        report=probe(self.url,KEY,'alice','bob',ca_file=str(self.cert))
        self.assertTrue(report['passed'])
        self.assertEqual(report['schema_version'], 1)
        self.assertNotIn('operator_supplied', report)
        self.assertEqual([x['observed_status'] for x in report['checks']],[200,403,400,403])
        encoded=json.dumps(report)
        for secret in [KEY,self.url,'alice','bob']:self.assertNotIn(secret,encoded)

    def test_untrusted_certificate_cannot_pass(self):
        report=probe(self.url,KEY,'alice','bob')
        self.assertFalse(report['passed'])
        self.assertTrue(all(x.get('error')=='connection_or_tls_error' for x in report['checks']))

    def test_revision_pair_cli_preserves_checks(self):
        output = io.StringIO()
        with patch.dict(os.environ, {'CORTEXSTATE_API_KEY': KEY}), contextlib.redirect_stdout(output):
            code = main(['--url', self.url, '--allowed-user', 'alice', '--denied-user', 'bob',
                         '--ca-file', str(self.cert), '--source-revision', 'a' * 40,
                         '--gateway-config-sha256', 'b' * 64])
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report['schema_version'], 2)
        self.assertEqual(report['operator_supplied'], {
            'source_revision': 'a' * 40, 'gateway_config_sha256': 'b' * 64})
        self.assertEqual([c['observed_status'] for c in report['checks']], [200, 403, 400, 403])
        for secret in (KEY, 'alice', 'bob', self.url):
            self.assertNotIn(secret, output.getvalue())

    def test_wrong_key_fails_and_cli_reports_failure_without_secrets(self):
        output=io.StringIO()
        with patch.dict(os.environ,{'CORTEXSTATE_API_KEY':'w'*40}),contextlib.redirect_stdout(output):
            code=main(['--url',self.url,'--allowed-user','alice','--denied-user','bob','--ca-file',str(self.cert)])
        self.assertEqual(code,1)
        self.assertFalse(json.loads(output.getvalue())['passed'])
        self.assertNotIn('w'*40,output.getvalue())

    def test_redirect_does_not_forward_credentials(self):
        class Redirect(BaseHTTPRequestHandler):
            calls=0
            def do_POST(self):
                type(self).calls+=1
                self.send_response(307);self.send_header('Location',self.path+'/redirected');self.end_headers()
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Redirect)
        self.wrap_server(server)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            report=probe(f'https://localhost:{server.server_port}',KEY,'alice','bob',ca_file=str(self.cert))
            self.assertFalse(report['passed'])
            self.assertEqual(Redirect.calls,4)
            self.assertTrue(all(x['observed_status']==307 for x in report['checks']))
        finally:server.shutdown();server.server_close();thread.join()

    def test_html_success_page_is_not_a_memory_service(self):
        class Login(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(200);self.end_headers();self.wfile.write(b'<html>Login</html>')
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Login);self.wrap_server(server)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            report=probe(f'https://localhost:{server.server_port}',KEY,'alice','bob',ca_file=str(self.cert))
            self.assertFalse(report['passed']);self.assertFalse(report['checks'][0]['passed'])
        finally:server.shutdown();server.server_close();thread.join()

class QualificationConfiguration(unittest.TestCase):
    def test_bad_evidence_stops_before_network(self):
        sha, digest = 'a' * 40, 'b' * 64
        for source, config in [(None, digest), (sha, None), ('', ''), ('short', digest),
                               (sha, 'x' * 64), (sha, digest + '\n'), (sha, sha),
                               ('alice', digest), (sha, 'bob')]:
            with self.subTest(source=source, config=config), patch('cortexstate.qualification.build_opener') as network:
                with self.assertRaises(ValueError):
                    probe('https://example.invalid', KEY, 'alice', 'bob',
                          source_revision=source, gateway_config_sha256=config)
                network.assert_not_called()

    def test_hex_key_cannot_be_reported_as_revision(self):
        err = io.StringIO()
        with patch.dict(os.environ, {'CORTEXSTATE_API_KEY': 'c' * 40}), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as exit_info:
                main(['--url', 'https://example.invalid', '--allowed-user', 'alice',
                      '--denied-user', 'bob', '--source-revision', 'c' * 40,
                      '--gateway-config-sha256', 'b' * 64])
        self.assertEqual(exit_info.exception.code, 2)
        self.assertNotIn('c' * 40, err.getvalue())


    def test_insecure_or_credential_bearing_urls_are_rejected_before_request(self):
        for url in ['http://localhost','https://user:pass@host','https://host/?token=x','https://host/#x','https://host:notaport']:
            with self.subTest(url=url),self.assertRaises(ValueError):probe(url,KEY,'alice','bob')

    def test_invalid_key_scope_or_timeout_is_rejected(self):
        for key,allowed,denied,timeout in [('', 'alice','bob',10),(KEY,'alice','alice',10),(KEY,'','bob',10),(KEY,'alice','bob',0),(KEY,'alice','bob',float('nan'))]:
            with self.subTest(allowed=allowed,timeout=timeout),self.assertRaises(ValueError):
                probe('https://localhost',key,allowed,denied,timeout=timeout)

"""Read-only HTTPS authorization probe for an operator-authorized deployment.

Reports status/shape checks and optional operator-supplied revisions: never memory contents, credentials, or URLs.
It does not provision a gateway or establish end-user identity certification.
"""
import argparse
import json
import os
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, HTTPSHandler, build_opener

from .client import NoRedirect
from .memory import string


def probe(url, api_key, allowed_user, denied_user, *, ca_file=None, timeout=10,
          source_revision=None, gateway_config_sha256=None):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment):
        raise ValueError('qualification requires an HTTPS URL without credentials, query, or fragment')
    # Resolve malformed ports before any request or credential transmission.
    parsed.port
    if not isinstance(api_key, str) or len(api_key) < 32 or not api_key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in api_key):
        raise ValueError('provide a printable service key of at least 32 characters through the environment')
    string(allowed_user, 'allowed user')
    string(denied_user, 'denied user')
    if allowed_user == denied_user:
        raise ValueError('allowed and denied users must differ')
    if type(timeout) not in (int, float) or not 0 < timeout <= 60:
        raise ValueError('timeout must be greater than zero and at most 60 seconds')
    evidence = {}
    if source_revision is not None or gateway_config_sha256 is not None:
        values = (source_revision, gateway_config_sha256)
        if (not all(isinstance(value, str) for value in values)
                or not re.fullmatch(r'[0-9a-f]{40}', source_revision)
                or not re.fullmatch(r'[0-9a-f]{64}', gateway_config_sha256)
                or any(api_key in value or value in (allowed_user, denied_user) for value in values)):
            raise ValueError('invalid or incomplete deployment revision pair')
        evidence['operator_supplied'] = {'source_revision': source_revision,
                                         'gateway_config_sha256': gateway_config_sha256}
    context = ssl.create_default_context(cafile=ca_file)
    opener = build_opener(HTTPSHandler(context=context), NoRedirect())
    checks = [
        ('authorized_read', '/v1/memories/stats', {'scope': {'user': allowed_user}}, 200),
        ('cross_user_denial', '/v1/memories/stats', {'scope': {'user': denied_user}}, 403),
        ('tenant_spoof_denial', '/v1/memories/stats', {'scope': {'tenant': '__qualification_other_tenant__', 'user': allowed_user}}, 400),
        # Missing required arguments ensure this cannot promote a candidate even
        # if the operator accidentally supplies an overprivileged key.
        ('learning_permission_denial', '/v1/learning/promote', {'scope': {'user': allowed_user}}, 403),
    ]
    results = []
    for name, path, payload, expected in checks:
        request = Request(url.rstrip('/') + path,
                          json.dumps(payload).encode(),
                          {'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
        status, valid_shape, error = None, True, None
        try:
            with opener.open(request, timeout=timeout) as response:
                status = response.status
                if status == 200:
                    raw = response.read(65537)
                    if len(raw) > 65536:
                        valid_shape = False
                    else:
                        try:
                            body = json.loads(raw)
                            stats = body.get('result') if isinstance(body, dict) else None
                            valid_shape = isinstance(stats, dict) and type(stats.get('live')) is int and stats['live'] >= 0
                        except (ValueError, UnicodeError):
                            valid_shape = False
        except HTTPError as exc:
            status = exc.code
            exc.close()
        except (URLError, TimeoutError, OSError):
            error = 'connection_or_tls_error'
        results.append({'check': name, 'expected_status': expected, 'observed_status': status,
                        'passed': status == expected and valid_shape and error is None,
                        **({'error': error} if error else {})})
    return {'schema_version': 2 if evidence else 1, **evidence, 'kind': 'https_authorization_probe',
            'passed': all(item['passed'] for item in results),
            'checks': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--allowed-user', required=True)
    parser.add_argument('--denied-user', required=True)
    parser.add_argument('--ca-file', help='explicit CA bundle for a private gateway; TLS verification stays enabled')
    parser.add_argument('--source-revision', help='deployed Git commit (40 lowercase hex digits)')
    parser.add_argument('--gateway-config-sha256', help='public configuration artifact digest (64 lowercase hex digits)')
    args = parser.parse_args(argv)
    try:
        result = probe(args.url, os.environ.get('CORTEXSTATE_API_KEY', ''),
                       args.allowed_user, args.denied_user, ca_file=args.ca_file,
                       source_revision=args.source_revision, gateway_config_sha256=args.gateway_config_sha256)
    except (ValueError, OSError):
        parser.exit(2, 'Invalid probe configuration. Check the HTTPS URL, CA bundle, service key environment variable, distinct user IDs, and optional revision pair.\n')
    print(json.dumps(result, sort_keys=True))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

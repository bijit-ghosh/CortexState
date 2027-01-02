"""Exercise the image's default command on an isolated Docker network."""
import json
import os
import secrets
import subprocess
import sys
import time
import uuid

image = sys.argv[1]
key = secrets.token_hex(24)
policy = dict(tenant="team", principal="smoke", permissions=["memory:read", "memory:write"])
name = "scope-" + uuid.uuid4().hex


def docker(*args, check=True):
    return subprocess.run(["docker", *args], text=True, capture_output=True,
                          check=check, timeout=45)


def start():
    os.environ["CORTEXSTATE_KEYS"] = json.dumps({key: policy})
    docker("run", "-d", "--network", "none", "--name", name,
           "-v", name + ":/data", "-e", "CORTEXSTATE_KEYS", image)


def ready():
    for _ in range(30):
        if docker("exec", name, "python", "-c",
                  "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/ready', timeout=2)",
                  check=False).returncode == 0:
            return
        time.sleep(.3)
    raise RuntimeError("Container failed readiness")


def verify(mode):
    result = docker("exec", name, "python", "-c", """
import json, os, sys, urllib.request, urllib.error
key = next(iter(json.loads(os.environ['CORTEXSTATE_KEYS'])))
def call(action, user, **fields):
    request = urllib.request.Request('http://127.0.0.1:8787/v1/memories/' + action,
        json.dumps(dict(scope=dict(user=user), **fields)).encode(),
        {'Content-Type':'application/json', 'Authorization':'Bearer ' + key})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read()
if sys.argv[1] == 'write':
    call('add', 'alice', text='persistent marker')
if b'persistent marker' not in call('list', 'alice'):
    raise RuntimeError('missing scoped memory')
try:
    call('list', 'bob')
except urllib.error.HTTPError as exc:
    if exc.code != 403:
        raise
else:
    raise RuntimeError('cross-user access allowed')
""", mode, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr)


docker("volume", "create", name)
try:
    start()
    if docker("wait", name).stdout.strip() == "0" or "every key requires allowed_users" not in docker("logs", name).stderr:
        raise RuntimeError("Expected unscoped key rejection")
    docker("rm", name)
    policy["allowed_users"] = ["alice"]
    start()
    ready()
    verify("write")
    docker("rm", "-f", name)
    start()
    ready()
    verify("read")
finally:
    docker("rm", "-f", name, check=False)
    docker("volume", "rm", name)

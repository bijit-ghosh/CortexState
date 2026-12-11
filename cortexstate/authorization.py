"""Native authorization for trusted backends; not an end-user identity provider."""
import hashlib
import secrets
import threading
import time
from .memory import string

PERMISSIONS = {
    "memory:read", "memory:write", "memory:delete", "memory:purge",
    "learning:read", "learning:record", "learning:propose",
    "learning:evaluate", "learning:approve", "learning:rollback",
    "learning:delete", "model:invoke",
}


ROLES = {
    "reader": frozenset({"memory:read", "learning:read"}),
    "writer": frozenset({"memory:read", "memory:write", "memory:delete", "learning:read", "learning:record"}),
    "reviewer": frozenset({"memory:read", "learning:read", "learning:evaluate", "learning:approve"}),
    "admin": frozenset(PERMISSIONS),
    # Explicit aliases for the learning-ledger branch's role vocabulary.
    "memory": frozenset(p for p in PERMISSIONS if p.startswith('memory:')) | frozenset({'model:invoke'}),
    "learning": frozenset({'learning:read', 'learning:record', 'learning:propose'}),
    "evaluator": frozenset({'learning:evaluate'}),
    "approver": frozenset({'learning:approve', 'learning:rollback', 'learning:delete'}),
}


def _credential_policy(value):
    """Normalize a legacy tenant key or a least-privilege service principal."""
    if isinstance(value, str):
        # Preserve an explicit migration path; it is rejected by default.
        string(value, "tenant")
        return {"tenant": value, "permissions": frozenset({"*"}), "legacy": True}
    if not isinstance(value, dict) or set(value) - {"tenant", "principal", "permissions", "allowed_users", "roles"}:
        raise ValueError("credential values must be a tenant or a principal policy")
    tenant = string(value.get("tenant"), "tenant")
    principal = string(value.get("principal", "service"), "principal", 256)
    if not principal.isascii() or any(ord(character) < 32 or ord(character) == 127 for character in principal):
        raise ValueError("principal must contain printable ASCII characters only")
    if "roles" in value and "permissions" in value:
        raise ValueError("choose roles or permissions, not both")
    roles = value.get("roles")
    if roles is not None:
        if not isinstance(roles, list) or not roles or any(not isinstance(r, str) or r not in ROLES for r in roles):
            raise ValueError("unknown or empty roles")
        permissions = sorted(set().union(*(ROLES[r] for r in roles)))
    else:
        permissions = value.get("permissions")
    if not isinstance(permissions, list) or not permissions:
        raise ValueError("principal credentials require a non-empty permissions list")
    if any(not isinstance(item, str) or item not in PERMISSIONS for item in permissions):
        raise ValueError("principal credentials contain an unknown permission")
    if len(set(permissions)) != len(permissions):
        raise ValueError("principal permissions must be unique")
    allowed_users = value.get("allowed_users")
    if "allowed_users" in value:
        if not isinstance(allowed_users, list) or not 1 <= len(allowed_users) <= 1000:
            raise ValueError("allowed_users must contain 1 to 1000 user IDs")
        for user in allowed_users:
            string(user, "allowed user")
        if len(set(allowed_users)) != len(allowed_users):
            raise ValueError("allowed_users must be unique")
        allowed_users = frozenset(allowed_users)
    return {"tenant": tenant, "principal": principal,
            "permissions": frozenset(permissions), "allowed_users": allowed_users,
            "legacy": False}


class ScopedTokens:
    """Process-local opaque tokens. Issue only from an authenticated trusted backend.

    Restart revokes all tokens. No token minting endpoint is exposed to clients.
    Tokens cannot mint children and never expand their parent's authority.
    """
    def __init__(self, credentials, *, clock=time.monotonic, capacity=10000):
        if type(capacity) is not int or not 1 <= capacity <= 100000:
            raise ValueError("invalid token capacity")
        if not isinstance(credentials, dict) or not credentials:
            raise ValueError('at least one parent credential required')
        for key in credentials:
            string(key, 'API key', 512)
            if len(key) < 32 or not key.isascii():
                raise ValueError('API keys must be ASCII and at least 32 characters')
        self._parents = {key: _credential_policy(value) for key, value in credentials.items()}
        self._clock, self._capacity = clock, capacity
        self._tokens = {}
        self._lock = threading.Lock()

    def issue(self, parent_key, *, user, permissions, ttl_seconds=300, agent=None, session=None):
        parent = self._parents.get(parent_key)
        if parent is None or parent['legacy']:
            raise PermissionError("explicit parent principal required")
        string(user, 'user')
        if parent['allowed_users'] is not None and user not in parent['allowed_users']:
            raise PermissionError("user outside parent scope")
        if not isinstance(permissions, list) or not permissions or any(not isinstance(p, str) or p not in parent['permissions'] for p in permissions):
            raise PermissionError("permissions exceed parent")
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("token lifetime must be 1 to 900 seconds")
        for name, value in [('agent', agent), ('session', session)]:
            if value is not None: string(value, name)
        with self._lock:
            # Revocation may have occurred while validating the requested scope.
            if self._parents.get(parent_key) is not parent:
                raise PermissionError("revoked parent principal")
            now = self._clock()
            self._tokens = {k:v for k,v in self._tokens.items() if v['expires'] > now}
            if len(self._tokens) >= self._capacity:
                raise ValueError("token capacity reached")
            token = secrets.token_urlsafe(48)
            self._tokens[token] = {'parent': parent_key, 'expires': now + ttl_seconds,
                                   'user': user, 'permissions': frozenset(permissions),
                                   'agent': agent, 'session': session}
            return token

    def resolve(self, token, current_credentials):
        with self._lock:
            item = self._tokens.get(token)
            if item is None: return None
            if self._clock() >= item['expires']:
                del self._tokens[token]
                return None
            parent = current_credentials.get(item['parent'])
            original = self._parents.get(item['parent'])
            if parent is None or parent != original: return None
            return {**parent, 'permissions': item['permissions'],
                    'allowed_users': frozenset({item['user']}),
                    'agent': item['agent'], 'session': item['session'],
                    'credential_identity': 'key:' + hashlib.sha256(item['parent'].encode()).hexdigest()}

    def bind(self, memory, token):
        """Return a token-bound memory client, rechecking expiry/revocation per call."""
        return AuthorizedMemory(memory, lambda: self.resolve(token, self._parents))

    def revoke(self, token):
        with self._lock:
            return self._tokens.pop(token, None) is not None

    def revoke_parent(self, parent_key):
        """Revoke this issuer's delegation authority and all its existing children.

        Process-local and terminal for this issuer instance. This does not remove
        the service key from a running HTTP server; rotate that mapping separately.
        Calls already past authorization may finish.
        """
        with self._lock:
            if self._parents.pop(parent_key, None) is None:
                return False
            self._tokens = {token: policy for token, policy in self._tokens.items()
                            if policy['parent'] != parent_key}
            return True


def authorize(policy, permission, scope):
    if '*' not in policy['permissions'] and permission not in policy['permissions']:
        raise PermissionError('forbidden')
    if scope.tenant != policy['tenant']:
        raise PermissionError('forbidden')
    users = policy.get('allowed_users')
    if users is not None and scope.user not in users:
        raise PermissionError('forbidden')
    if any(policy.get(name) is not None and getattr(scope, name) != policy[name]
           for name in ('agent', 'session')):
        raise PermissionError('forbidden')


class AuthorizedMemory:
    """Supported principal-bound memory interface. Raw Memory remains trusted storage.

    Do not expose raw Memory or its database connection to untrusted callers.
    """
    _methods = {**{name: 'memory:read' for name in
                  ('get', 'list', 'search', 'history', 'context', 'stats')},
                'add': 'memory:write', 'update': 'memory:write',
                'delete': 'memory:delete', 'purge_expired': 'memory:purge'}

    def __init__(self, memory, policy):
        self.__memory, self.__policy = memory, policy

    def __getattr__(self, name):
        if name not in self._methods: raise AttributeError(name)
        def call(*args, scope, **kwargs):
            policy = self.__policy() if callable(self.__policy) else self.__policy
            if policy is None: raise PermissionError('expired or revoked principal')
            authorize(policy, self._methods[name], scope)
            return getattr(self.__memory, name)(*args, scope=scope, **kwargs)
        return call

# Single sign-on with Authentik

The service authenticates against Authentik as a normal OpenID Connect client.
Authentik answers one question - administrator, user, or nobody here - and this
service keeps the finer split (`user_ti` plans timers, `user_ro` only watches)
in its own account list.

Every setting comes from the environment, because a client secret is a deployment
fact.

## 1. Groups in Authentik

Create two groups (Directory → Groups):

| Group | Grants |
| --- | --- |
| `rc-timercontrol-admins` | the `admin` role: everything, including accounts |
| `rc-timercontrol-users` | a user account; the service decides `user_ti` or `user_ro` |

Add the people who may sign in to one of them. An account in neither group is
refused, even when Authentik authenticates it.

## 2. Scope mapping for the groups

Directory → Customization → **Property Mappings** → Create → **Scope Mapping**:

- Name: `groups`
- Scope name: `groups`
- Expression:

```python
return {
    "groups": [group.name for group in request.user.ak_groups.all()],
}
```

Without this mapping the provider sends no group list and every login ends with
`The account is in neither rc-timercontrol-users nor rc-timercontrol-admins`.

## 3. Provider and application

Applications → Providers → Create → **OAuth2/OpenID Provider**:

| Field | Value |
| --- | --- |
| Name | `timercontrol` |
| Client type | `Confidential` |
| Redirect URI | `https://timer.example.com/api/auth/oidc/callback` (exact match, no trailing slash) |
| Signing key | the self-signed certificate Authentik offers |
| Scopes | `openid`, `email`, `profile` and the `groups` mapping from step 2 |

Then Applications → Create:

| Field | Value |
| --- | --- |
| Name | `Timer Control` |
| Slug | `timercontrol` |
| Provider | `timercontrol` |

The **issuer** is on the provider page: `OpenID Configuration Issuer`, usually

```
https://auth.example.com/application/o/timercontrol/
```

Copy the **Client ID** and **Client Secret** from the provider page (the secret is
shown once).

## 4. Environment of the container

In the Komodo stack (compose passes these through):

```
OIDC_ISSUER=https://auth.example.com/application/o/timercontrol/
OIDC_CLIENT_ID=<client id>
OIDC_CLIENT_SECRET=<client secret>
OIDC_REDIRECT_URL=https://timer.example.com/api/auth/oidc/callback
OIDC_SCOPE=openid profile email groups
OIDC_ADMIN_GROUP=rc-timercontrol-admins
OIDC_USER_GROUP=rc-timercontrol-users
# Which claim carries the group list and which the account name. The defaults are
# Authentik's; a name containing "@" is refused by the account rules.
OIDC_ROLE_CLAIM=groups
OIDC_USERNAME_CLAIM=preferred_username
# true keeps the local password login as a way in when Authentik is down
OIDC_LOCAL_LOGIN=true
# optional; without it a random key is generated once in /state/session.key
SESSION_SECRET=<random string>
```

Restart the container. The login page now offers "Mit dem Identitätsanbieter
anmelden" above the local form.

Behind a reverse proxy the service must know its public URL:
`OIDC_REDIRECT_URL` has to match what the browser reaches, not what the container
sees internally.

## 5. What happens at the first sign-in

1. Authentik authenticates the person and redirects back with the group list.
2. `rc-timercontrol-admins` → the account gets the **Administrator** role.
3. `rc-timercontrol-users` → the account is created with **Nur Lesen**. An
   administrator may raise it to **Timer-Verwaltung** under **Accounts**; the provider
   says "user" and leaves that decision to the service, so the next sign-in keeps
   it.
4. An account in no group is refused with a message naming both groups.

An account that Authentik owns has no local password: "Reset password", the own
password change and the password login itself are refused for it, so the provider
stays the only way in - its lockout, its policies and its second factor keep
applying. The local login form stays for accounts this service owns.

## 6. Keeping the way in

`OIDC_LOCAL_LOGIN=true` keeps the password login behind the provider button. That
is the break-glass path: when Authentik is unreachable or misconfigured, the local
administrator can still sign in. Set it to `false` once single sign-on runs, and
keep one local admin account that is not used otherwise.

The user list in the service is not connected to Authentik beyond the name: a
rename there produces a second account on the next sign-in.

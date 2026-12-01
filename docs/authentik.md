# Single sign-on with Authentik

The service authenticates against Authentik as a standard OpenID Connect client.
Authentik decides whether a user is an administrator, a regular user, or denied access.
This service stores the finer permission split (`user_ti` plans timers, `user_ro` is read-only)
in its own account table.

Every OIDC setting comes from environment variables, because a client secret belongs to the deployment.

## 1. Groups in Authentik

Open Directory > Groups in Authentik and create two groups:

| Group | Grants |
| --- | --- |
| `rc-timercontrol-admins` | the `admin` role: full access, including account management |
| `rc-timercontrol-users` | a user account; the service assigns `user_ti` or `user_ro` |

Add each person who may sign in to one of these groups. The service refuses an account
that belongs to neither group, even when Authentik authenticates it.

## 2. Scope mapping for the groups

Open Directory > Customization > Property Mappings, choose Create, and pick Scope Mapping:

- Name: `groups`
- Scope name: `groups`
- Expression:

```python
return {
    "groups": [group.name for group in request.user.ak_groups.all()],
}
```

Without this mapping, Authentik does not send a group list and every sign-in fails with
`The account is in neither rc-timercontrol-users nor rc-timercontrol-admins`.

## 3. Provider and application

Open Applications > Providers, choose Create, and pick OAuth2/OpenID Provider:

| Field | Value |
| --- | --- |
| Name | `timercontrol` |
| Client type | `Confidential` |
| Redirect URI | `https://timer.example.com/api/auth/oidc/callback` (exact match, no trailing slash) |
| Signing key | the self-signed certificate Authentik provides |
| Scopes | `openid`, `email`, `profile`, and the `groups` mapping from step 2 |

Next, open Applications and choose Create:

| Field | Value |
| --- | --- |
| Name | `Timer Control` |
| Slug | `timercontrol` |
| Provider | `timercontrol` |

Find the issuer on the provider page under `OpenID Configuration Issuer`, usually:

```
https://auth.example.com/application/o/timercontrol/
```

Copy the Client ID and Client Secret from the provider page (Authentik displays the secret once).

## 4. Environment of the container

Set these variables in the Komodo stack (compose passes them through to the container):

```
OIDC_ISSUER=https://auth.example.com/application/o/timercontrol/
OIDC_CLIENT_ID=<client id>
OIDC_CLIENT_SECRET=<client secret>
OIDC_REDIRECT_URL=https://timer.example.com/api/auth/oidc/callback
OIDC_SCOPE=openid profile email groups
OIDC_ADMIN_GROUP=rc-timercontrol-admins
OIDC_USER_GROUP=rc-timercontrol-users
# Claim names for the group list and the account name. The defaults match
# Authentik; the account rules refuse any username containing "@".
OIDC_ROLE_CLAIM=groups
OIDC_USERNAME_CLAIM=preferred_username
# true keeps local password login available when Authentik is down
OIDC_LOCAL_LOGIN=true
# optional static administrator token for scripts and direct browser sign-in
ADMIN_TOKEN=
# optional; without it, the service generates a random key once in /state/session.key
SESSION_SECRET=<random string>
```

Restart the container. The login page now displays "Mit dem Identitätsanbieter
anmelden" above the local login form.

Behind a reverse proxy, `OIDC_REDIRECT_URL` must match the public URL the browser opens.
Using the container's internal address breaks the OIDC callback.

## 5. What happens at the first sign-in

1. Authentik authenticates the user and redirects back with the group list.
2. If the user is in `rc-timercontrol-admins`, the service assigns the Administrator role.
3. If the user is in `rc-timercontrol-users`, the service creates the account with Nur Lesen.
   An administrator can raise it to Timer-Verwaltung under Accounts; because Authentik only
   reports the user group, subsequent sign-ins keep the role set in this service.
4. If the user belongs to neither group, the service refuses sign-in with a message naming both groups.

An account created through Authentik does not store a local password. The service refuses
"Reset password", self-service password changes, and local password login for that account,
so Authentik's lockout, policies, and second factor remain enforced. The local login form
remains active for accounts created locally in this service.

## 6. Keeping the way in

`OIDC_LOCAL_LOGIN=true` keeps the local password login available alongside the provider button.
When Authentik is unreachable or misconfigured, a local administrator can still sign in through
this break-glass path. Set `OIDC_LOCAL_LOGIN=false` once single sign-on works, and keep one
unused local admin account for recovery.

Setting `ADMIN_TOKEN` enables a second direct sign-in option for administrators and scripts,
even when `OIDC_LOCAL_LOGIN=false`. The login card offers an admin-token form that posts to
`/api/auth/token-login` and opens a normal session cookie; API scripts can also pass
`Authorization: Bearer <token>`. Rotating or removing `ADMIN_TOKEN` invalidates existing
token sessions when the container restarts.

The service matches Authentik users by username only: renaming a user in Authentik creates a
second account on the next sign-in.

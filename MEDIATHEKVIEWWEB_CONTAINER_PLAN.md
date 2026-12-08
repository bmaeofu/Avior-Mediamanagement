# MediathekViewWeb as a container in the Avior Mediamanagement stack

## Context

Add MediathekViewWeb (web UI + JSON API) to `C:/repos/DVBviewer_timer` as a third, independently addressable container alongside `avior-mediamanagement` and `movie-db`. The service gets its own host port (default `10020`) and is published to users through the existing external HTTPS reverse proxy, so the browser sees a secure origin. End state: on the UNRAID host, `mediathekviewweb` serves the UI and `/api/query` on port `10020`, with OpenSearch and Valkey as internal dependencies and persistent data under `/mnt/user/appdata/avior_mediamanagement/mediathekviewweb/`.

## Approach

1. **Create the build context** `vendor/mediathekviewweb/` in the Avior repo with five files, all new (no equivalents exist in the repo): the verified `Containerfile` and `browser-uuid.patch` from `C:/repos/mediathek`, plus `server-no-block.patch` so the web server starts while OpenSearch is still connecting, `toggle-uuid.patch` for the second `crypto.randomUUID()` call, and `cookie-no-prompt.patch` to suppress the upstream ad-cookie dialog.

   `vendor/mediathekviewweb/Containerfile`:

   ```dockerfile
   FROM node:25-alpine AS builder

   RUN apk add --no-cache git
   WORKDIR /src
   ARG UPSTREAM_REF=master
   RUN git clone --depth 1 --branch "${UPSTREAM_REF}" https://github.com/mediathekview/mediathekviewweb.git .
   COPY browser-uuid.patch /tmp/browser-uuid.patch
   RUN git apply /tmp/browser-uuid.patch

   RUN npm ci --prefix server
   RUN npm run build --prefix server
   RUN npm ci --omit=dev --prefix server
   RUN npm ci --prefix client
   RUN npm run build --prefix client

   RUN mkdir -p /dist/client /dist/data && \
       cp -R /src/server/dist/* /dist/ && \
       cp -R /src/client/dist/* /dist/client/

   FROM node:25-alpine
   ENV NODE_ENV=production
   RUN addgroup -S mediathekviewweb && adduser -S mediathekviewweb -G mediathekviewweb
   WORKDIR /mediathekviewweb
   COPY --from=builder /dist .
   RUN chown mediathekviewweb:mediathekviewweb /mediathekviewweb/data
   USER mediathekviewweb
   EXPOSE 8000
   CMD ["node", "app.js"]
   ```

   `vendor/mediathekviewweb/browser-uuid.patch` (verbatim; the fallback uses `crypto.getRandomValues()` where `crypto.randomUUID()` is absent, which fixes the Chrome start failure on plain HTTP):

   ```diff
   diff --git a/client/src/lib/utils.ts b/client/src/lib/utils.ts
   --- a/client/src/lib/utils.ts
   +++ b/client/src/lib/utils.ts
   @@ -4,3 +4,16 @@ declare const umami: {
    };
    
   +function createUniqueId(): string {
   +  if (typeof crypto.randomUUID === 'function') {
   +    return crypto.randomUUID();
   +  }
   +
   +  const bytes = crypto.getRandomValues(new Uint8Array(16));
   +  bytes[6] = (bytes[6] & 0x0f) | 0x40;
   +  bytes[8] = (bytes[8] & 0x3f) | 0x80;
   +
   +  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
   +  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
   +}
   +
    export function initializeAnalytics(): void {
   @@ -11,5 +24,5 @@ export function initializeAnalytics(): void {
        const umamiIdKey = 'mvw_uuid';
        let uniqueId = localStorage.getItem(umamiIdKey);
        if (!uniqueId) {
   -      uniqueId = crypto.randomUUID();
   +      uniqueId = createUniqueId();
          localStorage.setItem(umamiIdKey, uniqueId);
   ```

   If upstream `master` has moved so `git apply` fails, keep the patch content and change only `ARG UPSTREAM_REF=master` to the newest upstream commit/tag whose `client/src/lib/utils.ts` still has the two hunk contexts shown above; do not change the patch body.

2. **Add three services to `compose.yaml`** after the existing `movie-db` service. Keep the existing services untouched. Use explicit `container_name` values, matching the repo convention that makes `docker exec` and stack tooling stable.

   ```yaml
     mediathekviewweb:
       build:
         context: ./vendor/mediathekviewweb
         dockerfile: Containerfile
         args:
           UPSTREAM_REF: ${MEDIATHEKVIEWWEB_REF:-master}
       image: mediathekviewweb:local
       pull_policy: build
       container_name: mediathekviewweb
       restart: unless-stopped
      user: "${PUID:-99}:${PGID:-100}"
       depends_on:
         - mediathekviewweb-opensearch
         - mediathekviewweb-valkey
       environment:
         OPENSEARCH_HOST: mediathekviewweb-opensearch
         VALKEY_HOST: mediathekviewweb-valkey
         DATA_DIRECTORY: /mediathekviewweb/data/
       ports:
         - "${MEDIATHEKVIEWWEB_PORT:-10020}:8000"
       volumes:
         - /mnt/user/appdata/avior_mediamanagement/mediathekviewweb/app-data:/mediathekviewweb/data:rw

     mediathekviewweb-opensearch:
       image: opensearchproject/opensearch:3
       container_name: mediathekviewweb-opensearch
       restart: unless-stopped
       group_add:
         - "100"
       environment:
         discovery.type: single-node
         bootstrap.memory_lock: "true"
         OPENSEARCH_JAVA_OPTS: -Xms512m -Xmx512m
         DISABLE_INSTALL_DEMO_CONFIG: "true"
         DISABLE_SECURITY_PLUGIN: "true"
       ulimits:
         memlock:
           soft: -1
           hard: -1
         nofile:
           soft: 65536
           hard: 65536
       volumes:
         - /mnt/user/appdata/avior_mediamanagement/mediathekviewweb/opensearch:/usr/share/opensearch/data:rw

     mediathekviewweb-valkey:
       image: valkey/valkey:9-alpine
       container_name: mediathekviewweb-valkey
       restart: unless-stopped
      user: "${PUID:-99}:${PGID:-100}"
      # No save/AOF: the index is rebuilt and no host sysctl is needed.
      command: ["--save", "", "--appendonly", "no"]
       volumes:
         - /mnt/user/appdata/avior_mediamanagement/mediathekviewweb/valkey:/data:rw
   ```

  `pull_policy: build` is required: without it, Komodo attempts to pull `mediathekviewweb` from a registry and fails with `pull access denied`. Do not publish ports `9200` or `6379`; only the app gets the dedicated host port. Do not add the service to `avior-mediamanagement`'s `MOVIE_DB_URL`/proxy code: the external reverse proxy handles public HTTPS and targets `http://<unraid-host>:10020`. OpenSearch keeps its upstream UID 1000 and only joins group 100: running it as `PUID`/`PGID` is not possible because `/usr/share/opensearch/config` is not readable for UID 99.

3. **Document the deployment contract in `README.md`** in the *Deploy with Komodo on UNRAID* section, immediately after the paragraph beginning `Compose mounts the user share /mnt/user/media` (currently line 33). Add one short paragraph stating: the stack also provides MediathekViewWeb on host port `10020` (`MEDIATHEKVIEWWEB_PORT` overrides it), the reverse proxy should target that port for both `/` and `/api/...`, its data live under `/mnt/user/appdata/avior_mediamanagement/mediathekviewweb/`, and OpenSearch runs with mmap disabled so no host kernel setting is needed. Do not document implementation details of the patches.

4. **Prepare the UNRAID host before the first deploy** (commands for the README paragraph's operator, and for the verification below):

   ```sh
   mkdir -p /mnt/user/appdata/avior_mediamanagement/mediathekviewweb/{app-data,opensearch,valkey}
   chown -R nobody:users /mnt/user/appdata/avior_mediamanagement/mediathekviewweb
   chmod -R g+rwX /mnt/user/appdata/avior_mediamanagement/mediathekviewweb
   find /mnt/user/appdata/avior_mediamanagement/mediathekviewweb -type d -exec chmod g+s {} +
   ```

   Never mount or operate on `/mnt/disk*`. `group_add: "100"` gives each container UNRAID's `users` group; OpenSearch keeps its internal UID 1000 and writes through the group.

## Critical files & anchors

- `compose.yaml` — append after the `movie-db` service (ends at current line 144); `ports`, `environment`, and `volumes` keys must match step 2 exactly.
- `vendor/mediathekviewweb/Containerfile` — new; clones upstream and applies the patch before `npm run build`.
- `vendor/mediathekviewweb/browser-uuid.patch` — new; two hunks in `client/src/lib/utils.ts`.
- `vendor/mediathekviewweb/server-no-block.patch` — new; one hunk in `server/app.ts`, removes the await before `app.listen`.
- `vendor/mediathekviewweb/toggle-uuid.patch` — new; one hunk in `client/src/lib/components/Toggle.svelte`, fallback for `crypto.randomUUID()` on HTTP.
- `vendor/mediathekviewweb/cookie-no-prompt.patch` — new; one hunk in `client/src/App.svelte`, never asks for ad consent and never loads AdSense.
- `README.md` — *Deploy with Komodo on UNRAID*, paragraph ending `...considers only .mkv files for planning.` (line 33).
- `tests/test_config.py::test_the_stack_passes_every_environment_variable_the_loader_reads` (line 270) — existing compose conformance test; must stay green.

## Verification

Run from `C:/repos/DVBviewer_timer` unless a step says UNRAID host:

1. `docker compose config --quiet` — exits 0; `docker compose config` shows `mediathekviewweb` published as `10020:8000` and no published `9200`/`6379`. `TMDB_API_KEY` remains a required variable of the existing film-database service; `GIT_TOKEN` is optional.
2. `python -m pytest tests/test_config.py -q` — existing compose test passes; the new services do not alter Avior environment forwarding.
3. `docker compose up -d --build mediathekviewweb mediathekviewweb-opensearch mediathekviewweb-valkey` — image builds, all three containers start. Expect the build log to show `git apply` succeeding and `vite build` completing. A `git apply` failure means the upstream ref moved; follow the fallback in step 1 and rebuild.
4. On the UNRAID host: `docker exec mediathekviewweb-opensearch id` — output includes `groups=...100(users)...`. If `100` is missing, the stack is still running the old compose: redeploy from the updated repo.
5. On the UNRAID host: `docker exec mediathekviewweb-opensearch curl -sS http://localhost:9200` — JSON response with `"cluster_name": "docker-cluster"`. If it reports `AccessDeniedException` on `/usr/share/opensearch/data/nodes`, repeat the host ownership commands from step 4 and recreate the container.
6. `docker logs mediathekviewweb` — after indexing (several minutes on a fresh volume) the log reaches `{ step: 'waiting' }`; `connect ECONNREFUSED` must be gone. `503` during indexing is expected. An `IndexCreateBlockException` means an old compose still sets `cluster.blocks.create_index`; pull and deploy the stack again.
7. `curl -sS -X POST http://<unraid-host>:10020/api/query -H 'Content-Type: application/json' -d '{"queries":[],"size":1}'` — HTTP 200 JSON with `result.results`, `result.queryInfo`, and `err: null`.
8. Open the configured HTTPS proxy address for MediathekViewWeb in Chrome and check DevTools Console: no `crypto.randomUUID is not a function`; the search field accepts `#Tatort` and returns results. This is the observable proof that the proxy/secure-origin path works.
9. `docker compose ps` — all three new containers are `Up`; `mediathekviewweb` is the only one with a host port.

## Assumptions & contingencies

- The external HTTPS reverse proxy already exists outside this repository and can target `http://<unraid-host>:10020`. If the proxy instead joins the compose network, change only the target to `http://mediathekviewweb:8000` and leave the published port in place for direct diagnostics.
- Port `10020` is free on the UNRAID host. If it is occupied, set `MEDIATHEKVIEWWEB_PORT` in the Komodo stack environment; no other file changes.
- Upstream `master` is an acceptable build source; `MEDIATHEKVIEWWEB_REF` can pin a commit without changing build logic.
- No Avior frontend tab or in-app proxy route is added: the container is reached through the external reverse proxy on its own port, not through `/movie-db`-style path proxying. MediathekViewWeb emits absolute `/assets/...` and `/api/...` paths, so a path-prefixed proxy would require HTML rewriting and is deliberately not used.

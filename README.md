# Envoy Control Plane

A minimal **REST xDS control plane** for Envoy, written with FastAPI. It serves Envoy's
listener and cluster configuration over HTTP, generated from a single human-friendly
`data.json` file — so you describe *"this port, these routes, that backend"* and the
control plane translates it into full Envoy protobuf-shaped resources.

Envoy runs in Docker with almost no static config of its own: it knows only how to reach
the control plane, then fetches everything else at runtime and re-polls every 5 seconds.

## Layout

| File | Role |
|---|---|
| `main.py` | The control plane. Serves CDS/LDS, builds Envoy resources from `data.json`. |
| `data.json` | The only file you edit to change routing. High-level listener/service definitions. |
| `envoy.yaml` | Envoy's bootstrap config — just enough to find the control plane. |
| `Makefile` | `make run-envoy` — starts the Envoy container with the right ports published. |

## How it works

```
curl :8082 → Envoy listener → route match → cluster → backend (:8050)
                   ↑
                   │ CDS + LDS, polled every 5s
                   │
             control plane (:8050) ← reads data.json
```

`envoy.yaml` is deliberately thin. It contains one static cluster — `controlplane`,
pointing at `host.docker.internal:8050` — plus `cds_config` and `lds_config` telling
Envoy to fetch clusters and listeners from it. Everything else is dynamic.

`main.py` exposes:

- **`POST /v3/discovery:clusters`** — CDS. One Envoy cluster per `service` in `data.json`.
- **`POST /v3/discovery:listeners`** — LDS. One listener per `listener` entry, with the
  route table embedded in its `http_connection_manager`.
- **`GET /greeting?name=…`** — a demo backend, so the proxied path has something to hit.
  This is why the control plane and the backend share port 8050; in a real setup they'd
  be separate services.

Routes are embedded in the listener rather than served over RDS, so there are only two
discovery endpoints to implement.

**Config changes are picked up live.** `data.json` is re-read on every discovery request,
and `version_info` is a SHA-256 of the file's contents. When you edit the file the hash
changes, Envoy notices on its next poll and applies the new config — no restart of either
uvicorn or Envoy. Expect it to take effect within ~5–10s.

## Configuration — `data.json`

A flat list of entries, each tagged with a `type`.

```json
[
  { "type": "listener", "name": "main", "address": "0.0.0.0", "port": 8082 },
  { "type": "service",  "name": "example", "listener": "main",
    "backend": { "addr": "host.docker.internal", "port": 8050 },
    "routes":  [ { "match": { "prefix": "/" } } ],
    "domains": [ "foo.bar.tld" ] }
]
```

### `listener` — where Envoy accepts traffic

| Field | Required | Notes |
|---|---|---|
| `name` | yes | Envoy resource name. |
| `port` | yes | Must be inside the range the Makefile publishes (8080–8090). |
| `address` | no | Defaults to `0.0.0.0`. Must be a bindable IP, **never** a DNS name. |

### `service` — a backend plus the routes that reach it

| Field | Required | Notes |
|---|---|---|
| `name` | yes | Becomes the Envoy **cluster** name. |
| `backend.addr` / `backend.port` | yes | The upstream. A DNS name is fine here (clusters are `STRICT_DNS`). |
| `routes[].match` | yes | Passed to Envoy **verbatim** — `prefix`, `path`, `safe_regex` all work with no code change. |
| `domains` | no | Virtual host domains, matched against the `Host` header. Defaults to `["*"]`. |
| `listener` | no | Which listener to attach to. **Omit it and the service attaches to every listener.** |

Note that `domains: ["foo.bar.tld"]` means a plain `curl localhost:8082` returns **404** —
the Host header has to match. Either send it explicitly or add `"*"` to `domains`:

```bash
curl -H "Host: foo.bar.tld" "http://localhost:8082/greeting?name=world"
```

## Running it

Two terminals.

```bash
# 1. control plane + demo backend
uv run main.py

# 2. Envoy
make run-envoy
# then, inside the container:
envoy -c /host/envoy.yaml
```

Then:

```bash
curl -H "Host: foo.bar.tld" "http://localhost:8082/greeting?name=world"
# "Hello, world"
```

### Checking what Envoy actually loaded

The admin interface on port 9000 is the fastest way to tell whether a config was accepted:

```bash
curl localhost:9000/listeners                       # listeners currently bound
curl localhost:9000/clusters | grep -v max_         # clusters + per-endpoint stats
curl localhost:9000/config_dump                     # everything, as JSON
curl -s localhost:9000/stats | grep -E '(cds|lds)\.update_(success|rejected|failure)'
```

`update_rejected` climbing means Envoy fetched your config and refused it — check the
Envoy log for the validation error. `upstream_cx_connect_fail` climbing on a cluster
means the config was fine but the backend is unreachable.

## Gotchas on macOS + Docker

Every one of these presents as a hang, a silent no-op, or a 503 — all were hit building this.

**`127.0.0.1` in a cluster address means the container, not your Mac.** Any upstream
running on the host must be addressed as `host.docker.internal`. This applies to the
`controlplane` cluster in `envoy.yaml` *and* to `backend.addr` in `data.json`. Symptom:
the control plane never logs a request, or proxied requests 503 with `Connection refused`.

**`dns_lookup_family: V4_ONLY` is required.** `host.docker.internal` resolves to both an
IPv6 and an IPv4 address, and Envoy's default `AUTO` prefers IPv6 — but the container has
no IPv6 route, so every connection fails. Set on both the static and generated clusters.

**`--network=host` does not work on macOS.** The container joins the Docker Desktop Linux
VM's network namespace, not your Mac's, so nothing is reachable from the host. Publish
ports instead — which the Makefile does.

**Ports are fixed at `docker run`.** The Makefile publishes `8080-8090` as a range so that
changing a listener port in `data.json` doesn't require editing it. Move a listener
outside that range and you must update the Makefile and restart the container; the
listener will bind fine inside the container but be unreachable from your Mac.

## Further reading

- **[envoyproxy/envoy](https://github.com/envoyproxy/envoy)** — the Envoy source. The
  `api/envoy/config/` and `api/envoy/extensions/` protobuf definitions are the ground
  truth for every field name and `@type` URL used in `main.py`; when a config is rejected,
  the `.proto` is the fastest place to see what was actually expected.
- **[envoyproxy/examples](https://github.com/envoyproxy/examples/blob/main/)** — runnable
  reference configurations, each with its own `docker-compose` setup. Useful for seeing a
  working shape of a feature (TLS, gRPC, rate limiting, front proxy) before wiring it into
  `data.json`.

---

# Envoy Proxy — Overview

Envoy is a high-performance network proxy originally built at Lyft and now a graduated CNCF project. It sits between services and shuttles network traffic between them — but the reason it's used so widely is everything it does *while* forwarding that traffic.

## What it is

At its core, Envoy is an **L4 (TCP/UDP) and L7 (HTTP, gRPC) proxy**. A client connects to Envoy, and Envoy decides where to forward the connection, how to load-balance it across backends, what to do when a backend is slow or dead, and records metrics about all of it along the way.

It handles the cross-cutting network concerns you'd otherwise reimplement in every service:

- Load balancing across backends
- Retries, timeouts, and circuit breaking
- Health checking
- TLS termination
- Rate limiting
- Observability — detailed stats, distributed tracing, access logs

## Core concepts

### Listener — how traffic gets *in*

A listener binds an IP:port and accepts inbound connections, then runs a chain of **filters** (such as `http_connection_manager`) that inspect and route each request.

- Its bind address must be a real, local, bindable IP — `0.0.0.0` (all interfaces) or `127.0.0.1` (localhost). **Not a DNS name.**
- The filter chain is where routing decisions happen: match a request, pick a cluster.

### Cluster — where traffic goes *out*

A cluster is a named group of upstream hosts (your actual backend services). Envoy load-balances across a cluster's endpoints and health-checks them.

- A cluster endpoint address *can* be a DNS name (e.g. `host.docker.internal`) when using `STRICT_DNS` or `LOGICAL_DNS`, because Envoy is connecting *out* and will resolve it.
- The listener's route picks *which* cluster; the cluster decides *which host* in the group handles the request.

### Listener vs. Cluster addresses — the key distinction

Both use a `socket_address` block with the same shape, but they mean **opposite directions**:

| | Listener `socket_address` | Cluster endpoint `socket_address` |
|---|---|---|
| Direction | Inbound (bind) | Outbound (connect) |
| Meaning | "Accept connections on this IP:port" | "Connect to this upstream host" |
| DNS names allowed? | **No** — must be a bindable IP | **Yes** — with `STRICT_DNS`/`LOGICAL_DNS` |
| Example | `0.0.0.0:8080` | `host.docker.internal:8080` |

The listener's `route.cluster` must exactly match a cluster `name` you're serving, or Envoy accepts the listener but fails to route (`no healthy upstream` / `NR` in the logs).

## xDS — dynamic configuration

Instead of hardcoding everything in `envoy.yaml`, Envoy can fetch its configuration dynamically over the **xDS** discovery APIs:

- **LDS** — Listeners
- **CDS** — Clusters
- **RDS** — Routes
- **EDS** — Endpoints
- **SDS** — Secrets (certs/keys)

A server that answers these APIs is a **control plane**. Envoy either polls it (REST xDS) or receives pushes over a gRPC stream (gRPC xDS). This is what lets a system reconfigure its network topology live, as services come and go, without restarting the proxy.

### Two levels of `@type` in a REST xDS response

Each element of the `resources[]` array is a `google.protobuf.Any`, and there are **two distinct `@type` URLs** that answer different questions:

1. **Resource-level** (the `Any` wrapper) — *what kind of resource is this?*
   - Listener: `type.googleapis.com/envoy.config.listener.v3.Listener`
   - Cluster: `type.googleapis.com/envoy.config.cluster.v3.Cluster`
2. **Filter-level** (inside `typed_config`) — *what kind of filter config is packed here?*
   - `type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager`
   - `type.googleapis.com/envoy.extensions.filters.http.router.v3.Router`

Both are required. A missing resource-level `@type` produces: *"missing @type in Any is only allowed for an empty object."*

### REST vs. gRPC xDS

- **REST** (`api_type: REST`) — Envoy *polls* the control plane on `refresh_delay`, re-fetching every interval regardless of change. Simpler to implement, chattier.
- **gRPC** (`api_type: GRPC`) — push-based streaming, incremental updates. More efficient, more work to build.

## Where Envoy is used

- **Service meshes** — Istio and Consul use Envoy as the sidecar proxy next to each service instance, intercepting all its traffic. The mesh control plane (Istiod, etc.) is a large-scale xDS server.
- **API gateway / edge proxy** — the front door to a cluster, terminating TLS and routing external traffic in. Envoy Gateway and Gloo are built on it.

## Mental model

Envoy is a **programmable proxy** whose entire configuration — what it listens on, where it routes, who the backends are — can be driven remotely and updated live over xDS.

```
request → listener → filter chain → route → cluster → endpoint (upstream host)
          (inbound bind)                     (outbound target)
```

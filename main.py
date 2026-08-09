import hashlib
import json
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response

app = FastAPI()

CONFIG_PATH = Path(__file__).parent / "data.json"

def load_config():
    raw = CONFIG_PATH.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()[:12]

def cluster(name: str, addr: str, port: int):
    return {
        "@type": "type.googleapis.com/envoy.config.cluster.v3.Cluster",
        "name": name,
        "type": "STRICT_DNS",
        "connect_timeout": "5s",
        "dns_lookup_family": "V4_ONLY",
        "load_assignment": {
            "cluster_name": name,
            "endpoints": [
                {
                    "lb_endpoints": [
                        {
                            "endpoint": {
                                "address": {
                                    "socket_address": {
                                        "address": addr,
                                        "port_value": port,
                                    }
                                }
                            }
                        }
                    ]
                }
            ],
        },
    }

def virtual_host(service: dict):
    return {
        "name": f"{service['name']}_vhost",
        "domains": service.get("domains", ["*"]),
        "routes": [
            {"match": route["match"], "route": {"cluster": service["name"]}}
            for route in service.get("routes", [])
        ],
    }

def listener(name: str, addr: str, port: int, virtual_hosts: list):
    return {
        "@type": "type.googleapis.com/envoy.config.listener.v3.Listener",
        "name": name,
        "address": {
            "socket_address": {
                "address": addr,
                "port_value": port,
            }
        },
        "filter_chains": [
            {
                "filters": [
                    {
                        "name": "envoy.filters.network.http_connection_manager",
                        "typed_config": {
                            "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
                            "stat_prefix": name,
                            "route_config": {
                                "name": f"{name}_route",
                                "virtual_hosts": virtual_hosts,
                            },
                            "http_filters": [
                                {
                                    "name": "envoy.filters.http.router",
                                    "typed_config": {
                                        "@type": "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }

def build(entries: list):
    listener_entries = [e for e in entries if e["type"] == "listener"]
    services = [e for e in entries if e["type"] == "service"]

    clusters = [
        cluster(s["name"], s["backend"]["addr"], s["backend"]["port"]) for s in services
    ]
    listeners = [
        listener(
            l["name"],
            l.get("address", "0.0.0.0"),
            l["port"],
            [virtual_host(s) for s in services if s.get("listener", l["name"]) == l["name"]],
        )
        for l in listener_entries
    ]
    return clusters, listeners


@app.get("/greeting")
def greet(name: str):
    return f"Hello, {name}"

@app.post("/v3/discovery:{resource_type}")
async def resources(request: Request, resource_type: str):
    entries, version = load_config()
    clusters, listeners = build(entries)

    if resource_type == "clusters":
        return {"version_info": version, "resources": clusters}
    elif resource_type == "listeners":
        return {"version_info": version, "resources": listeners}
    else:
        return Response("Unsupported resource type", media_type="text/plain", status_code=400)

if __name__ == "__main__":
    uvicorn.run(app,port = 8050)

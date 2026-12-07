<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/brand/derate-banner-dark.svg">
    <img src="docs/screenshots/brand/derate-banner.svg" width="100%" alt="derate — I want it to be simple to run multiple models on your own machine, without recoding the API.">
  </picture>
</p>

I started this while bringing up an agent swarm for Jarvis, my self-hosted coding agent. The containers kept crashing and I had no way to watch them — which one died, why, or whether it ever had the memory to run at all. So I built derate.

Planning and orchestration for DGX Spark clusters, for any model you want to run. It measures how fast your machines actually talk to each other, works out from that how to split a model across them, refuses launches that would run out of memory, and puts every model behind a single endpoint.

## How it works

derate does not run inference. vLLM, SGLang and llama.cpp do that, as containers
derate's own launcher starts on each node. derate measures the interconnect,
resolves the model to a shape, plans the parallelism from the two, refuses
launches that will not fit — naming the term that blew the budget and the change
that would work — and fronts the result behind one endpoint. Every one of those
is decided from a measurement rather than a default; `docs/CONTRACTS.md` has
the numbers.

## Screenshots

<table>
<tr>
<td width="50%"><img src="docs/screenshots/dashboard.png" alt="Dashboard: nodes, deployments, tokens/sec, watts, and GiB free, with a plan and routing panel on the right."><br><sub>Dashboard — every deployment, every node, live</sub></td>
<td width="50%"><img src="docs/screenshots/cluster.png" alt="Cluster floor: machines, deployments and providers as a graph, with each link labeled measured or never measured."><br><sub>Cluster — the interconnect, drawn as a graph, each link labeled measured or not</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/model-detail.png" alt="A model open on the Models screen, with a refusal on one node and a fit verdict with real numbers on another."><br><sub>A refusal, and the arithmetic it's based on — same gate, same numbers, either way it comes out</sub></td>
<td width="50%"><img src="docs/screenshots/chat.png" alt="Chat screen listing every model and its endpoint, POSTing to the same OpenAI-compatible route any client would use."><br><sub>Chat — talks to the endpoint over the same route any client does</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/spend.png" alt="Spend screen: requests by target, local cost derived from measured power draw, cloud cost as the provider reports it."><br><sub>Spend — local cost from measured watts, cloud cost as billed</sub></td>
<td width="50%"><img src="docs/screenshots/setup.png" alt="First-run setup walkthrough, step 1 of 4, showing the detected GPU and its measured memory bandwidth."><br><sub>First run — a five-step walkthrough on a fresh install</sub></td>
</tr>
</table>

More: [`models`](docs/screenshots/models.png) (fit verdicts against every model on the hub), [`settings`](docs/screenshots/settings.png) (coordinator, cluster, and node config).

## Install

**Linux only today.** The install script sets up a container, and the flags
it passes are Linux-host features: `--network host` does not reach the LAN
under Docker Desktop, `--gpus` needs the NVIDIA container toolkit, and
`--pid=host` has no host to name. macOS and Windows are on the roadmap.

1. **Run this on machine one.** It becomes the coordinator and serves the UI
   on `:8080`. That alone is a working single-node cluster.

   ```bash
   f=$(mktemp) && curl -fsSL https://raw.githubusercontent.com/Pizzaman213/derate/main/install.sh -o "$f" \
     && echo "f838a438b3f552b80cb9ece1f78821d5204724d48cd74e5fcca8b64aef0ecd4d  $f" | sha256sum -c - \
     && sh "$f"
   ```

   The hash is `install.sh`'s at this commit, so a script altered on the way
   fails `sha256sum -c` instead of running as root. Every release prints it
   again in the publish workflow's run summary; a mismatch after an update
   means this README is older than the script, not that you should skip the
   check.

   Or, if you want the dev branch instead of the release, the same install
   with a different image — `ghcr.io/pizzaman213/derate/node-dev`, published
   by every push to `dev`. It is a package of its own rather than a tag on the
   released one, so nothing that pulls the line above can reach it:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Pizzaman213/derate/dev/install-dev.sh | sh
   ```

   Pass `--image ghcr.io/pizzaman213/derate/node-dev:latest` on each machine
   you add in step 4 as well: the image is not carried across the join, so a
   dev coordinator whose nodes were installed without it runs two builds at
   once.

2. **Open `http://127.0.0.1:8080` on machine one** — or from your laptop
   through a tunnel, `ssh -L 8080:127.0.0.1:8080 <machine one>`, then
   `http://127.0.0.1:8080`. The first admin can only be created from the
   coordinator's own loopback, so nobody else on the network can claim it
   first; from any other address the page shows that tunnel command instead
   of the form. A setup walkthrough runs on the first
   visit and takes five steps — read the machine, add a cloud provider if you
   want one, pick a first model and check it against the fit gate, add more
   machines, done. It ends by handing you the endpoint, with a QR code so a
   phone can reach it without anybody typing an IP address.

3. **Settings → Add a node is where a node's token comes from.** There is
   nowhere else to look. Press it and the coordinator mints an **enrollment
   token** and composes this whole next line for you — its own address and the
   token already filled in — ready to copy. The same card lists the nodes that
   turn up after it runs.

   ```bash
   f=$(mktemp) && curl -fsSL http://<coordinator>:8080/install.sh -o "$f" \
     && echo "<sha256>  $f" | sha256sum -c - \
     && sh "$f" --join http://<coordinator>:8080 --token ej_...
   ```

   The hash is the sha256 of the exact script the coordinator serves, so a
   script swapped in transit fails `sha256sum -c` instead of running as root.

4. **Run that on machine two.** The token lasts an hour and is spent by the
   machine that uses it, so the node is admitted on arrival: no approval step,
   nothing to click.

The permanent cluster token is a different thing, and it is not what you carry
around — it only makes a *candidate*. A node that reaches the coordinator
without a live enrollment token, over mDNS or with that permanent token, waits
instead; Settings → Add a node is also where you admit it.

One image, one container, role decided at runtime. The script checks Docker,
pulls `ghcr.io/pizzaman213/derate/node`, and runs it with host networking and a
data volume; `--dry-run` prints the `docker run` it would use and stops,
`--uninstall` reverses it. That `docker run` is the whole of what it does, and
is still supported by hand:

```bash
docker run --network host --gpus all --pid=host \
    -v derate:/data ghcr.io/pizzaman213/derate/node
```

`--gpus all` because the hardware probe is `nvidia-smi`, and a container
without one probes as unidentified hardware the planner will not place work
on — a node that joins, reports healthy, and shows zeros. `--pid=host`
because on GB10 per-process accounting is the only memory number nvidia-smi
will still give you, and it only counts processes in its own namespace.
`install.sh` passes both for you.

## One endpoint

`derate/core/backend/serving/gateway/` is the only HTTP surface: 77 routes on the
coordinator, of which `/v1/models`, `/v1/chat/completions`, `/v1/completions`,
`/v1/embeddings` and the audio routes are the OpenAI-compatible ones. Every
model in the cluster is listed there, whether it is a deployment this control
plane launched or a model on a remote provider.

Routing is per served name — `least_outstanding` by default, with
`weighted_capacity` for unequal nodes, `cache_affinity`, `failover`,
`cost_aware`, and `local_first` to spill to a remote provider when the local
one saturates. Weights are recomputed on a 60 second cadence so a thermally
throttling node sheds share on its own, while outstanding counts and the
admitting flag are re-read on every selection, so a critical memory event takes
effect on the next request rather than at the next refresh.

`derate/core/backend/serving/providers/` makes OpenRouter, OpenAI, Anthropic, Together,
Groq, Ollama, and any OpenAI-compatible URL as `custom` into ordinary route
targets. No provider API key is ever rendered:
responses are scrubbed on the way to the screen, and there is no inverse.

Settings → Providers also offers ChatGPT plan sign-in and **Anthropic plan
(unofficial)** for a Claude subscription. Both use the normal model catalogue and explicit **Serve on the
API** workflow; connecting enables nothing automatically. The Claude connection
does not use or fall back to an API key, but [Anthropic does not permit this
third-party subscription routing](https://code.claude.com/docs/en/legal-and-compliance)
and may restrict the account. Account-level extra usage can still be billed.
Removing it from derate deletes local tokens, not remote Claude authorization.
See `derate/core/backend/serving/providers/README.md` for supported requests and live-verification limits.

The endpoint is not open. `/v1` answers only to a derate API key,
`Authorization: Bearer derate-<id>_<secret>`, minted on the **Keys** screen and
shown exactly once; the screens and `/api` answer only to a signed-in admin,
and the first admin is created by the first step of setup, from the
coordinator itself (loopback, or an `ssh -L` tunnel to it). A key belongs to an
org, expires (1 to 365 days), can be disabled, rotated or deleted, and carries
limits — tokens, requests and dollars per 30-day cycle, local and cloud pools,
rpm, tpm, concurrency, per-request caps, per model — that refuse with a 429
naming the limit that tripped. A key that names no rpm is held to 120, and one
that names no concurrency to 16 requests at once. Minting
or rotating a key, or enabling a disabled one, asks for the admin's password again. Every request row
records the key that sent it, so each key has its own usage page.
`GET /v1/key` tells a client what its key may do. See
`docs/guide/the-endpoint.md`.

## The cluster

A node announces itself over mDNS and the coordinator holds the roster;
`derate/core/backend/cluster/registry/` owns discovery, join, health and telemetry. One image
and one container serve both roles, decided at runtime — there is no separate
worker build, which is why **Install** below is nearly the same line twice.

Nodes are not assumed to be identical. The fit gate budgets against the
smallest one, and a machine that cannot carry
a tensor- or pipeline-parallel rank — a Raspberry Pi, anything without an
NVIDIA GPU, anything the node agent cannot start a container on — says so in the roster
rather than implying otherwise.

<p align="center"><img src="docs/screenshots/cluster.png" width="820" alt="Cluster floor: machines, deployments and providers as a graph, with each link labeled measured or never measured."></p>

## The screen

`derate/core/frontend/` is a React app the gateway serves itself, at the same origin as the API —
`/dashboard`, `/models`, `/cluster`, `/chat`, `/usage`, `/settings`, and
`/setup`. The path names the screen and its subject
(`/models/meta-llama/Llama-3.1-8B`); the query names what is selected
(`?node=`, `?link=`, `?dep=`). Every screen has a real URL, so a link to one
node's page is a link somebody can send.

There is no UI test runner. The gate is `tsc -b` plus a set of `*.check.mjs`
verifiers, each of which exists because a specific class of bug is invisible to
types, and `npm run screens` drives a real browser over every destination and
writes a PNG — the only thing here that sees what shipped rather than inferring
it from source.

An optional [standalone app-login wrapper](derate/core/backend/serving/apps/README.md#optional-login-for-independently-hosted-software)
uses the same branded form for independently hosted, loopback-only software.
It is explicitly enabled by a private env file, not by catalog settings, and
does not change existing apps. This mode is plaintext LAN HTTP, not encrypted
remote access; operators must remove upstream public listeners themselves.

## Operating: investigation-ready

derate records who did what -- every admin action in a hash-chained audit
table, every `/v1` request in `requests`, every HTTP request in `access` --
but some of it is only as good as its configuration. Set these on the
coordinator before you need them (`docs/FORENSICS.md` is how to use them):

```bash
DERATE_AUDIT_SINK=https://<collector>/...  # with DERATE_AUDIT_SINK_TOKEN; or tcp://<siem>:6514
DERATE_TRUSTED_PROXIES=<proxy ip/cidr>     # when a proxy fronts the UI or /v1
DERATE_PUBLIC_ORIGIN=https://...           # likewise
DERATE_EDGE_PORT=8089                      # cloudflared points here: /v1 only, never the UI
DERATE_EDGE_HOST=127.0.0.1                 # the docker bridge address if cloudflared is a container
DERATE_EDGE_CLIENT_HEADER=cf-connecting-ip
DERATE_REQUESTS_RETENTION_DAYS=90
DERATE_AUDIT_LOG_DAYS=400
DERATE_LOG_BACKUPS=14
```

The sink is off by default, and without it the audit chain's only copies are
on the box an intruder would be on. Without `DERATE_TRUSTED_PROXIES` behind a
proxy every recorded address is the proxy's; it takes addresses and CIDRs
only, and `*` or a `/0` stops the node at startup.

Point the tunnel at the edge port, never at `DERATE_PORT`; the edge answers
404 to everything but `/v1`, takes the caller's address from Cloudflare's
header and refuses a request that lacks it. Name only a header the edge itself
overwrites in `DERATE_EDGE_CLIENT_HEADER`: one a client can set would let it
choose the address every throttle and audit row records. A `/v1` body whose
`image_url` (or video/audio URL) names a private or LAN host is refused 400,
and a key id refused 20 times from one address in a minute, or 200 bad keys
of any id from it, is answered 429 until the minute passes. A key that
authenticated from that address inside the minute is still served.

Prefer an `https://` sink with `DERATE_AUDIT_SINK_TOKEN`. The `udp://` and
`tcp://` syslog transports are unauthenticated: anyone who can reach the
receiver can send lines that look like derate's, so a syslog receiver must
accept only the coordinator's address. Injected rows do not link into the
chain, so re-verifying it from the receiver's copy exposes them.

## Where things live

| Package | What it does |
|---|---|
| `derate/core/backend/contracts/` | The frozen types every other package agrees on |
| `derate/core/backend/cluster/registry/` | Node agent, mDNS discovery, join, health, telemetry |
| `derate/core/backend/cluster/links/` | Measures real interconnect bandwidth. The number everything turns on. |
| `derate/core/backend/models/resolver/` | HuggingFace id to `ModelShape`. Owns the quantization table. |
| `derate/core/backend/models/fit/` | The blocking out-of-memory gate. Refuses, and says what to change. |
| `derate/core/backend/models/planner/` | Chooses TP, PP, EP from measured facts |
| `derate/core/backend/models/deploy/` | launch lifecycle, progress classification, adopt and reap |
| `derate/core/backend/models/Drate_infrince/` | derate's own inference launcher: the engine table, one argv renderer per engine, the node-side container executor, the coordinator-side `Launcher` |
| `derate/core/backend/serving/gateway/` | One OpenAI endpoint, routing, admission control, and the built UI |
| `derate/core/backend/serving/providers/` | OpenRouter and other remote upstreams as route targets |
| `derate/core/backend/models/runtimes/` | The inference servers derate ships itself. Runs inside a model container. |
| `derate/core/frontend/` | The screen. Cluster graph, plan panel, refusal states. |

## Voice and TTS

The OpenAI surface covers audio too: `POST /v1/audio/speech`, `POST
/v1/audio/transcriptions`, and `GET /v1/realtime` relayed to a provider.
`GET /v1/models` reports a `modality` per model, and naming one on the wrong
endpoint is refused with the endpoint that would have worked — which matters
even if you never serve audio, because an OpenAI or OpenRouter catalog is
ingested wholesale and `tts-1` would otherwise sit in the chat picker.

Four ways to serve it, cheapest first: a **remote provider**, routed like any
other model; an **OpenAI-compatible server on the LAN** (Kokoro-FastAPI,
openedai-speech) added as a `custom` provider; a **Whisper deployment** on vLLM,
fit-checked like anything else and kept off the chat routes; or a **TTS
deployment** on the `tts` runtime, derate's own server
(`derate/core/backend/models/runtimes/tts.py`), because neither vLLM nor SGLang serves
`/v1/audio/speech` at all.

It writes `wav`, `mp3`, `flac`, `opus` and `pcm`; `aac` and `speed` are refused
by name, because a 1.5× that quietly returned a chipmunk is worse than a
sentence saying so. Voices are zero-shot clones — `<name>.wav` beside
`<name>.txt` under `DERATE_TTS_VOICE_DIR`. An audio deployment reports `—`
rather than a token rate: none is measured, and a zero would read as stalled.

## License

MIT — see `LICENSE`. Use it for anything, commercial included, without asking.

If you are running derate in production, please open an issue first and say
what you are building on. There are things worth knowing about sizing and
placement that are cheaper to hear before the deploy than after it.

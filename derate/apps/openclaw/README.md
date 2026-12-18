# OpenClaw

**This is not NemoClaw.** [NemoClaw](https://github.com/NVIDIA/NemoClaw) is
NVIDIA's command-line tool for running agents in sandboxes. It drives Docker
to start an OpenShell gateway and one sandbox container per agent, which no
derate app may do. This entry is the agent NemoClaw's tutorial deploys,
[OpenClaw](https://github.com/openclaw/openclaw), from the image NVIDIA
publishes for it, running alone.

Missing here: the OpenShell sandbox, the network policy, credential routing,
and the `nemoclaw` command. For those, install NemoClaw on a machine you choose
([guide](https://docs.nvidia.com/nemoclaw/v1/get-started)).

The image is `ghcr.io/nvidia/nemoclaw/v1/openclaw:v0.1.1`, with OpenClaw
2026.11.13 inside, for arm64 and amd64.

## Before you install

The agent runs shell commands and changes files without asking: OpenClaw calls
this **Full access** and it is its default. They run in the container as an
ordinary user, but the container is on this machine's network, so the agent can
reach whatever this machine can reach, services that listen only on `localhost`
included. It can also read its own derate key, which works for every model the
cluster serves. To be asked first, open the **Full
access** menu under the message box and pick **Ask me**; it applies to that
chat.

## What is set up for you

The same things OpenClaw's own **Quick start** sets, so there is nothing to run
first:

- **The model**: this cluster's, with every other model it serves in the picker.
- **The agent's workspace**, with OpenClaw's starting files. It is written to
  ask what to call you and settle its own name in the first chat; a small model
  may skip that, and "follow BOOTSTRAP.md" starts it.
- **Memory**: starting a new chat with `/new` saves the last one to the
  workspace's `memory` folder, where the agent can look it up.
- **Every tool**, without asking first, as above.

Left for you, because each needs an account or a choice: web search with a
search provider, chat channels such as Telegram or Discord, and the skills
marked "needs setup".

## What opens

OpenClaw's Control UI on port 19120: chat, sessions, agents and settings.
derate generates the password and shows it once; **Reset password** makes a new
one. There is no user name, so ignore the one derate shows.

- **On this machine, at `localhost`,** the password is enough.
- **From another machine,** each new browser also asks for one approval. The
  page shows a command; run it on this machine with `docker exec` in front:

  ```bash
  docker exec derate-app-openclaw openclaw devices approve <the id on the page>
  ```

  OpenClaw has no setting that turns this off. The page works at this machine's
  own name and at its private address; OpenClaw's docs say `.local` and
  `.ts.net` names work too. At another name it answers "Browser origin not
  allowed".

On plain http the password crosses the network in the clear. On a shared
network open it at this machine's Tailscale address instead
(`http://100.x.y.z:19120`), which Tailscale encrypts. An https address in front
of it, `tailscale serve` included, does not work: OpenClaw refuses a proxy it
was not told about.

## What it needs from the model

Tool calling, and at least 32,768 tokens of context. OpenClaw's instructions
and tools take 18,500 tokens before your first word, so at 32,768 it soon
starts summarising the chat; 65,536 is comfortable. Small models make mistakes
with its tools, and OpenClaw's own audit warns against giving one web access.

## Switching models

The picker under the message box lists every model the cluster serves,
including ones OpenClaw cannot use because they lack tool calling. It reads the
list when it starts: after launching a model, press **Stop** and then **Start** on the card.

derate's card does not change the model. A script that calls
`PUT /api/apps/openclaw/model` rewrites `openclaw.json`, and settings you
changed inside OpenClaw are lost. A key renewal keeps them.

## Where its data lives

Everything (settings, chats, approved browsers, the agent's files) is in
`/sandbox`, in the volume `derate-app-openclaw-data`. The agent's own folder is
`/sandbox/.openclaw/workspace`.

Once a month derate renews the key, and OpenClaw is away for about a minute and
a half. Updates come with derate; OpenClaw's own update check is off.

## Credits

OpenClaw is MIT licensed, copyright 2026 OpenClaw Foundation. NVIDIA's
packaging of it is Apache-2.0. `icon.png` is OpenClaw's own app icon, from
`apps/android/fastlane/metadata/android/en-US/images/icon.png` in its
repository. The screenshots are captures of a copy running against this
cluster.

> MIT License
>
> Copyright (c) 2026 OpenClaw Foundation
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

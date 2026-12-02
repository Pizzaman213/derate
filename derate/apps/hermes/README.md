# Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research:
an agent with long-term memory, skills, scheduled tasks and a web dashboard.
MIT licensed. This entry runs `nousresearch/hermes-agent:v0.23.5`, built for
arm64 and amd64.

## What opens

The Hermes dashboard on port 9119: chat, sessions, skills, memory, config and
logs. derate generates its login (user `derate`) and shows the password once;
**Reset password** makes a new one. The login is HTTP basic auth, which
travels in the clear on plain http -- Hermes has terminal tools, so on a shared
network reach it over https (Tailscale) or from this machine only.

## What it needs from the model

Tool calling on every turn, and at least 64,000 tokens of context. A local
model qualifies when it was launched with a tool-call parser; a provider model
when its provider lists tool support. The Apps card refuses anything else and
says why.

## How it reaches the cluster

`http://127.0.0.1:<coordinator port>/v1`, with a key minted for this app alone
that reaches every model the cluster serves. derate starts Hermes on the best
model that fits (tool calling, 64k context; a local one first) and you switch
models in Hermes itself. The key lasts 30 days and derate renews it 3 days
before it runs out -- Hermes restarts for a few seconds when it does, and keeps
its own config, including the model you picked.

## Where its data lives

Everything Hermes keeps -- config, memories, sessions, skills -- is in
`/opt/data`, in the volume `derate-app-hermes-data`. **Remove** keeps it;
Remove with "also delete data" does not. derate writes `config.yaml` once, at
install, and after that it is Hermes': a password reset or key renewal
rewrites only `.env`, which holds the key.

## Switching models

derate registers this cluster in `config.yaml` as a provider named `derate`
(under `providers:`), and Hermes lists every model the cluster serves from its
`/v1/models`. Switch with `/model <name>` in a chat or `hermes model` in a
terminal, choosing the `derate` provider. The bare `provider: custom` form is
refused by Hermes' switcher ("Unknown provider 'custom'"), which is why the
entry is named.

## Credits

`icon.png` is Hermes Agent's own app icon, from
`apps/bootstrap-installer/src-tauri/icons/128x128@2x.png` in its repository,
used under its MIT licence. The screenshots are captures of a copy running
against this cluster.

> MIT License
>
> Copyright (c) 2025 Nous Research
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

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
that reaches every model the cluster serves -- Hermes can switch models
itself; the one picked on the card is its default.

## Where its data lives

Everything Hermes keeps -- config, memories, sessions, skills -- is in
`/opt/data`, in the volume `derate-app-hermes-data`. **Remove** keeps it;
Remove with "also delete data" does not. `config.yaml`'s `model:` block and
`.env` are rewritten on every model change, password reset and key renewal.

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

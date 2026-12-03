# Open WebUI

[Open WebUI](https://github.com/open-webui/open-webui) by Open WebUI Inc.: a
chat workspace with documents, web search, voice and many users. Open WebUI
License (BSD-3-Clause with a branding clause). This entry runs
`ghcr.io/open-webui/open-webui:v0.13.5`, built for arm64 and amd64.

## What opens

The Open WebUI page on port 3080. derate creates its admin (user `derate`) and
shows the password once. **There is no Reset password**: Open WebUI reads the
login only while it has no users, so change the password inside Open WebUI
under Settings > Account, and if it is lost, Remove with "also delete data" and
install again. The password travels in the clear on plain http, so on a shared
network reach it over https (Tailscale) or from this machine only.

## What it needs from the model

Tool calling. Open WebUI attaches its built-in tools (the time, knowledge
search, asking the user) to every chat, and a model served without a tool-call
parser refuses the request. A local model qualifies when it was launched with
a parser; a provider model when its provider lists tool support. The Apps card
refuses anything else and says why. derate starts it on the best model that
fits, and the picker lists every model the cluster serves; switching to one
without tool calling fails each chat with vLLM's own sentence until an admin
turns the built-in tools off for that model under Admin Panel > Models.

## How it reaches the cluster

`http://127.0.0.1:<coordinator port>/v1`, with a key minted for this app alone
that reaches every model the cluster serves. The key lasts 30 days and derate
renews it 3 days before it runs out -- Open WebUI restarts for a few seconds
when it does. Persistent config (`ENABLE_PERSISTENT_CONFIG`) is off so the
renewed key always reaches it; the price is that changes under Admin Panel >
Settings last until the next restart. Users, chats, knowledge and each user's
own settings are ordinary data and do persist.

## Where its data lives

Everything Open WebUI keeps -- users, chats, knowledge, its database -- is in
`/app/backend/data`, in the volume `derate-app-open-webui-data`. **Remove**
keeps it; Remove with "also delete data" does not.

## Users

Sign-up is off: the admin adds users under Admin Panel > Users.

## Credits

`icon.png` is Open WebUI's own favicon, from `static/favicon.png` in its
repository, kept as it is because the Open WebUI License requires its branding
to stay intact. The screenshots are captures of a copy running against this
cluster.

> Open WebUI License
>
> Copyright (c) 2023- Open WebUI Inc. [Created by Timothy Jaeryang Baek]
> All rights reserved.
>
> Redistribution and use in source and binary forms, with or without
> modification, are permitted provided that the following conditions are met:
>
> 1. Redistributions of source code must retain the above copyright notice, this
>    list of conditions and the following disclaimer.
>
> 2. Redistributions in binary form must reproduce the above copyright notice,
>    this list of conditions and the following disclaimer in the documentation
>    and/or other materials provided with the distribution.
>
> 3. Neither the name of the copyright holder nor the names of its
>    contributors may be used to endorse or promote products derived from
>    this software without specific prior written permission.
>
> 4. Notwithstanding any other provision of this License, and as a material
>    condition of the rights granted herein, licensees are strictly prohibited
>    from altering, removing, obscuring, or replacing any "Open WebUI"
>    branding, including but not limited to the name, logo, or any visual,
>    textual, or symbolic identifiers that distinguish the software and its
>    interfaces, in any deployment or distribution, except in the following
>    circumstances: (i) deployments or distributions where the total number
>    of end users (defined as individual natural persons with direct access
>    to the application) does not exceed fifty (50) within any rolling
>    thirty (30) day period; (ii) the licensee has obtained specific prior
>    written permission from the copyright holder; or (iii) where the
>    licensee has obtained a duly executed enterprise license expressly
>    permitting such modification. For all other cases, any removal or
>    alteration of the "Open WebUI" branding shall constitute a material
>    breach of license.
>
> Materials governed by prior licenses retain those original license
> terms, as specified in LICENSE_HISTORY.
>
> By contributing to this project, you agree to the project's Contributor
> License Agreement (CONTRIBUTOR_LICENSE_AGREEMENT).
>
> THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
> AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
> IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
> DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
> FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
> DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
> SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
> CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
> OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
> OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

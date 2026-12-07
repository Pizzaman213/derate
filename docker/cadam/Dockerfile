# CADAM standalone adaptation; upstream and its compiler retain their GPL notices.
FROM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS source
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN git init . && git remote add origin https://github.com/Adam-CAD/CADAM.git \
    && git fetch --depth 1 origin 03323af4a2b7bad6cd460fd4193a4ce5a8654ffd \
    && git checkout --detach FETCH_HEAD
COPY standalone.patch /build/standalone.patch
RUN git apply --check /build/standalone.patch && git apply /build/standalone.patch
COPY overlay/ /build/overlay/
RUN cp -a /build/overlay/. /app/
COPY Dockerfile /build/Dockerfile
ENV HUSKY=0
RUN npm ci --ignore-scripts

FROM source AS test
USER node
RUN node --experimental-strip-types --test shared/*.test.ts src/server/*.test.ts src/components/chat/*.test.ts src/lib/*.test.ts

FROM source AS build
RUN npm run build && test -f .output/server/index.mjs \
    && test -f .output/public/Geist-Regular.ttf \
    && test -f .output/public/libraries/BOSL.zip \
    && test -f .output/public/libraries/BOSL2.zip \
    && test -f .output/public/libraries/MCAD.zip
# The archive contains complete corresponding application source and the build inputs,
# never dependencies, generated output, local configuration or persistent runtime data.
RUN mkdir -p /source-offer \
    && tar --exclude='./.git' --exclude='./node_modules' --exclude='./.output' \
       --exclude='./dist' --exclude='./.tanstack' --exclude='./.env' \
       --exclude='./.env.local' --exclude='./*.tsbuildinfo' \
       -czf /source-offer/cadam-standalone-0.1.0.tar.gz . -C / build

FROM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS runtime
LABEL org.opencontainers.image.title="CADAM standalone adaptation for derate" \
      org.opencontainers.image.licenses="GPL-3.0" \
      org.opencontainers.image.source="https://github.com/pizzaman213/derate/tree/dev/docker/cadam" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.revision="03323af4a2b7bad6cd460fd4193a4ce5a8654ffd"
WORKDIR /app
ENV NODE_ENV=production HOST=0.0.0.0 PORT=3094
RUN mkdir /data && chown node:node /data
COPY --from=build /app/.output/ ./.output/
COPY --from=build /app/LICENSE ./LICENSE
COPY --from=build /app/src/vendor/openscad-wasm/SOURCE-OFFER.txt ./OPENSCAD-SOURCE-OFFER.txt
COPY --from=build /source-offer/ /source-offer/
USER node
EXPOSE 3094
CMD ["node", ".output/server/index.mjs"]

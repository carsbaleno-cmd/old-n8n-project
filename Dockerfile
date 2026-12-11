FROM alpine:latest AS alpine
FROM docker.n8n.io/n8nio/n8n:2.33.4
COPY --from=alpine /sbin/apk /sbin/apk
COPY --from=alpine /lib/libapk.so* /lib/
USER root
RUN apk add --no-cache libreoffice
USER node

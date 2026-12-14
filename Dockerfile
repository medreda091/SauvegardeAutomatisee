# Image de l'outil de sauvegarde : Python + client PostgreSQL.
# Le client doit être au moins aussi récent que le serveur sauvegardé :
# postgresql-client d'Alpine suit les versions récentes de PostgreSQL.
FROM python:3.12-alpine

RUN apk add --no-cache postgresql-client \
    && addgroup -S sauvegarde \
    && adduser -S sauvegarde -G sauvegarde \
    && mkdir -p /sauvegardes \
    && chown sauvegarde:sauvegarde /sauvegardes

WORKDIR /app
COPY app/ app/
COPY sauvegarde.py .

ENV SAUVEGARDE_DOSSIER=/sauvegardes
VOLUME ["/sauvegardes"]

USER sauvegarde
ENTRYPOINT ["python", "sauvegarde.py"]
CMD ["liste"]

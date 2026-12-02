# Deployment auf Google Cloud Run

Diese Anleitung bringt den Drive-Connector auf Cloud Run, und zwar so:

- **Keine dauerhaft laufende Instanz.** Es gilt `min-instances=0`, also keine Kosten im Leerlauf.
- **Anmeldedaten in Google Cloud Storage.** Gespeichert werden die Client-Registrierung von claude.ai und die Google-Tokens, verschlüsselt. So überleben Anmeldungen das Herunterskalieren.
- **Client-Secret und Signierschlüssel kommen aus dem Secret Manager.**
- **Zugriff nur für das freigegebene Google-Konto.**

Alle Befehle laufen in einer Shell mit installierter und angemeldeter `gcloud` CLI, im Wurzelverzeichnis dieses Repositorys.

## 0. Variablen festlegen

```bash
export PROJECT_ID="mein-projekt"            # eigenes Google-Cloud-Projekt
export REGION="europe-west3"                # Frankfurt
export SERVICE="zentrale-drive"
export BUCKET="${PROJECT_ID}-gdrive-mcp-oauth"
export SA="gdrive-mcp-sa"
export ALLOWED_ACCOUNT="you@gmail.com"

gcloud config set project "$PROJECT_ID"
export PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
export SERVICE_URL="https://${SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app"
echo "$SERVICE_URL"
```

Cloud Run vergibt diese URL fest nach dem Muster `https://<dienst>-<projektnummer>.<region>.run.app`. Deshalb kennst du sie schon vor dem ersten Deployment.

## 1. APIs aktivieren

```bash
gcloud services enable drive.googleapis.com run.googleapis.com \
  secretmanager.googleapis.com storage.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com
```

## 2. OAuth-Zustimmungsbildschirm einrichten

In der Console unter **APIs & Dienste → OAuth-Zustimmungsbildschirm** (bzw. **Google Auth Platform**):

1. Nutzertyp **Extern** wählen.
2. App-Name und deine E-Mail als Support-Adresse eintragen.
3. Unter **Datenzugriff** diese Scopes hinzufügen:
   - `openid`
   - `.../auth/userinfo.email`
   - `.../auth/userinfo.profile`
   - `.../auth/drive`
4. Unter **Zielgruppe** auf **App veröffentlichen** klicken. Der Status ist dann **In production**.

Im Status „Testing“ lässt Google Refresh-Tokens nach 7 Tagen ablaufen, im Status „In production“ nicht. Wer den Server nutzen darf, regelt die Kontenliste aus Schritt 7, nicht die Testnutzerliste.

`drive` ist ein „eingeschränkter“ Scope. Solange die App nicht von Google geprüft ist, zeigt Google beim Anmelden die Warnung **„Google hat diese App nicht überprüft“**. Über **Erweitert → Weiter zu …** kannst du fortfahren. Für die private Nutzung ist das in Ordnung (bis 100 Nutzer); eine Prüfung durch Google ist nicht nötig.

## 3. OAuth-Client anlegen

Unter **APIs & Dienste → Anmeldedaten → Anmeldedaten erstellen → OAuth-Client-ID**:

- **Anwendungstyp:** Webanwendung
- **Autorisierte Weiterleitungs-URI:** die Ausgabe von `echo "${SERVICE_URL}/oauth2callback"`

Client-ID und Client-Secret notieren.

```bash
export CLIENT_ID="....apps.googleusercontent.com"
```

## 4. Secrets im Secret Manager anlegen

```bash
# Client-Secret (wird abgefragt, landet nicht in der Shell-History)
read -rs CLIENT_SECRET && printf '%s' "$CLIENT_SECRET" | \
  gcloud secrets create gdrive-mcp-client-secret --data-file=- && unset CLIENT_SECRET

# Fester Signierschlüssel für die Tokens des Servers und die Speicher-Verschlüsselung
python3 -c "import secrets; print(secrets.token_urlsafe(48), end='')" | \
  gcloud secrets create gdrive-mcp-jwt-signing-key --data-file=-
```

Den Signierschlüssel später nicht mehr ändern. Ein neuer Schlüssel macht alle gespeicherten Anmeldungen ungültig, und claude.ai muss sich neu verbinden.

## 5. Bucket für die Anmeldedaten

```bash
gcloud storage buckets create "gs://${BUCKET}" --location="$REGION" \
  --uniform-bucket-level-access --public-access-prevention
```

## 6. Dienstkonto mit minimalen Rechten

```bash
gcloud iam service-accounts create "$SA" --display-name="gdrive-mcp Cloud Run"
SA_EMAIL="${SA}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member="serviceAccount:${SA_EMAIL}" --role="roles/storage.objectUser"

for S in gdrive-mcp-client-secret gdrive-mcp-jwt-signing-key; do
  gcloud secrets add-iam-policy-binding "$S" \
    --member="serviceAccount:${SA_EMAIL}" --role="roles/secretmanager.secretAccessor"
done
```

Das Dienstkonto braucht **keinen** Zugriff auf Google Drive. Drive wird ausschließlich mit deinem eigenen OAuth-Token angesprochen.

## 7. Deployen

```bash
gcloud run deploy "$SERVICE" --source . --region "$REGION" \
  --service-account "$SA_EMAIL" \
  --allow-unauthenticated \
  --min-instances 0 --max-instances 1 \
  --cpu-boost --memory 1Gi --timeout 300 \
  --set-env-vars "^;^WORKSPACE_MCP_TRANSPORT=streamable-http;MCP_ENABLE_OAUTH21=true;WORKSPACE_MCP_STATELESS_MODE=true;WORKSPACE_EXTERNAL_URL=${SERVICE_URL};GOOGLE_OAUTH_REDIRECT_URI=${SERVICE_URL}/oauth2callback;GOOGLE_OAUTH_CLIENT_ID=${CLIENT_ID};WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS=${ALLOWED_ACCOUNT};WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS=https://claude.ai/api/mcp/auth_callback;WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND=gcs;WORKSPACE_MCP_OAUTH_PROXY_GCS_BUCKET=${BUCKET}" \
  --set-secrets "GOOGLE_OAUTH_CLIENT_SECRET=gdrive-mcp-client-secret:latest,FASTMCP_SERVER_AUTH_GOOGLE_JWT_SIGNING_KEY=gdrive-mcp-jwt-signing-key:latest"
```

Was die einzelnen Angaben bewirken:

- **`--allow-unauthenticated`:** Nötig, weil claude.ai den Dienst von Anthropics Servern aus aufruft. Die eigentliche Zugangskontrolle macht der Server selbst mit OAuth und der Kontenliste.
- **`--min-instances 0`:** Im Leerlauf läuft keine Instanz. Der erste Aufruf nach einer Pause dauert dafür ein paar Sekunden länger (Kaltstart).
- **`--max-instances 1`:** Begrenzt Kosten und Missbrauch. Mehr als eine Instanz braucht ein Einzelnutzer nicht.
- **`^;^`:** Setzt `;` als Trennzeichen für die Variablen, damit Kommas in den Werten möglich sind, z. B. für mehrere Konten. Nicht `@` verwenden: Das kollidiert mit dem `@` in der E-Mail-Adresse (Fehler „Bad syntax for dict arg“).

## 8. Prüfen

```bash
curl -s "${SERVICE_URL}/health"
```

Erwartet wird `{"status":"healthy",...}`. Ein Aufruf von `/mcp` ohne Token muss `401` liefern:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST "${SERVICE_URL}/mcp"
```

In den Logs sollten diese Zeilen stehen:

- `Google account allowlist active (1 account(s)).`
- `Using GCS for FastMCP OAuth proxy client_storage`

Logs ansehen:

```bash
gcloud run services logs read "$SERVICE" --region "$REGION" --limit 50
```

## 9. In claude.ai verbinden

1. In claude.ai **Einstellungen → Connectors → Benutzerdefinierten Connector hinzufügen** öffnen und als URL die Ausgabe von `echo "${SERVICE_URL}/mcp"` eintragen.
2. Auf **Verbinden** klicken. Es erscheint zuerst eine Bestätigungsseite des Servers, dann die Google-Anmeldung.
3. Mit dem freigegebenen Konto anmelden. Jedes andere Konto bekommt die Seite **„Konto nicht freigegeben“**.

## Später

- **Code aktualisieren:** Neuen Stand holen und neu bauen; mehr ist nicht nötig:

  ```bash
  git pull
  ```

  ```bash
  gcloud run deploy zentrale-drive --source . --region europe-west3
  ```

  Umgebungsvariablen, Secrets, Dienstkonto und Instanz-Einstellungen bleiben dabei erhalten, ebenso der Bucket und die Verbindung in claude.ai. Den langen Befehl aus Schritt 7 brauchst du nur beim ersten Deployment.
- **Konto ändern:**

  ```bash
  gcloud run services update "$SERVICE" --region "$REGION" --update-env-vars WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS=neu@example.com
  ```

  Die Änderung wirkt sofort auf alle Anfragen.
- **Alles widerrufen:**
  1. Unter <https://myaccount.google.com/permissions> den Zugriff der App entfernen.
  2. Den Inhalt des Buckets löschen:

     ```bash
     gcloud storage rm "gs://${BUCKET}/**"
     ```

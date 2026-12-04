# CrossOS

Sistema cliente-servidor para demostrar la interoperabilidad entre Windows y
Linux: cada equipo ejecuta un **agente** que reporta su sistema operativo,
recursos y procesos a un **servidor central**, que los muestra en una
**interfaz web** y permite transferir archivos entre equipos con verificación
SHA-256.

```
[Agente Windows] ──┐                          ┌── [Navegador]
                   ├── WSS + HTTPS ──► [Servidor FastAPI + SQLite] ◄── HTTPS + WSS
[Agente Linux]  ───┘
```

## Requisitos

- Python **3.10 o superior** en todos los equipos (en Windows, marca
  "Add Python to PATH" al instalarlo).
- Los equipos deben verse en la red (misma LAN, o VMs con red en modo **puente**).

## 1. Servidor

En el equipo que hará de servidor, dentro de la carpeta `crossos`:

```bash
# Linux
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-server.txt

# Windows (PowerShell)
py -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements-server.txt
```

Genera el certificado TLS (una sola vez) y arranca:

```bash
python -m server.gen_cert
python -m server
```

La primera vez se imprime el **usuario, la contraseña del administrador y la
clave de enrolamiento**. Quedan guardados en `server/config.json`, donde puedes
cambiarlos (reinicia el servidor después).

Abre el puerto 8443 en el firewall del servidor:

```powershell
# Windows (PowerShell como administrador)
New-NetFirewallRule -DisplayName "CrossOS" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow
```
```bash
# Linux con ufw
sudo ufw allow 8443/tcp
```

Entra desde el navegador a `https://IP-DEL-SERVIDOR:8443`. El navegador avisará
que el certificado es autofirmado: acepta la excepción.

> Si la IP del servidor cambia, vuelve a ejecutar `python -m server.gen_cert`
> y copia el nuevo `cert.pem` a los agentes.

## 2. Agente (en cada equipo)

Copia la carpeta `crossos` (basta con `agent/`, `shared/` y
`requirements-agent.txt`) y el archivo `server/certs/cert.pem` del servidor.

```bash
# Linux
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-agent.txt

# Windows
py -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements-agent.txt
```

Primera vez (registro):

```bash
python -m agent --server https://IP-DEL-SERVIDOR:8443 --key CLAVE_DE_ENROLAMIENTO --ca ruta/a/cert.pem
```

Siguientes veces solo hace falta `python -m agent`.

El agente crea en la carpeta del usuario:

| Carpeta | Uso |
|---|---|
| `~/CrossOS/compartido` (`C:\Users\<usuario>\CrossOS\compartido`) | Archivos que se pueden **enviar** desde este equipo |
| `~/CrossOS/recibidos` | Donde se **guardan** los archivos recibidos |
| `~/CrossOS/.agent` | Configuración y token del agente |

La clave de enrolamiento **no se guarda** en el equipo: solo se usa para
obtener un token propio. Si revocas el equipo desde la interfaz, tendrá que
registrarse otra vez con la clave.

> En Windows, si ejecutas el agente como **administrador** podrá leer el
> usuario de todos los procesos; sin privilegios, los procesos del sistema
> aparecen como "sin permiso". Es una diferencia real entre los dos sistemas
> y sirve para la exposición.

## 3. Guion para la demostración

1. Abre la interfaz: los dos equipos aparecen con su SO detectado
   automáticamente (insignia azul para Windows, naranja para Linux).
2. Entra a cada equipo → **Información**: compara la versión del kernel, el
   separador de rutas (`\` y `/`), el fin de línea (CRLF y LF) y de dónde se
   obtuvo cada dato (registro de Windows y `/etc/os-release`).
3. **Recursos**: gráficas en vivo. Abre un programa pesado en un equipo y
   observa cómo sube el CPU.
4. **Procesos**: ordena por CPU o memoria y filtra por nombre.
5. Pon un archivo en `compartido` del equipo Linux → pestaña **Archivos** →
   envíalo al Windows. En **Transferencias** se ve el estado y el SHA-256; el
   archivo aparece en `recibidos`.
6. Prueba con un archivo llamado `CON.txt` o `reporte:final.txt` desde Linux:
   en Windows llega como `_CON.txt` o `reporte_final.txt`.
7. Desconecta el cable de red o cierra un agente: en unos 20 s aparece como
   desconectado, y en **Eventos** queda registrado.

## Estructura

```
crossos/
├── shared/          protocolo de mensajes y manejo de nombres de archivo
├── server/          FastAPI: API, WebSockets, SQLite, transferencias
│   ├── web/         interfaz (HTML, CSS, JS y Chart.js incluido, funciona sin internet)
│   └── gen_cert.py  certificado TLS autofirmado
├── agent/           recolectores del SO, cliente WebSocket, transferencias
├── docs/protocolo.md  mensajes, flujo de transferencias y diferencias Windows/Linux
└── tests/           pruebas (python -m pytest tests)
```

## Seguridad implementada

- **Agentes:** registro con clave de enrolamiento; después, un token por equipo
  que se guarda hasheado en el servidor. Los equipos se pueden revocar.
- **Administrador:** inicio de sesión con cookie firmada (HMAC, `HttpOnly`,
  `SameSite=Strict`) y retraso ante intentos fallidos.
- **Cifrado:** HTTPS y WSS con certificado propio; el agente verifica el
  certificado del servidor.
- **Sin ejecución remota:** el agente solo acepta una lista cerrada de
  solicitudes de consulta y transferencia. No existe un "ejecutar comando".
- **Transferencias:** las inicia solo el administrador; usan tokens de un solo
  uso, solo se leen archivos de `compartido` y solo se escribe en `recibidos`,
  con protección contra `../`, nombres saneados, sin sobrescribir, verificación
  SHA-256 en tres puntos y comprobación de espacio libre antes de descargar.
- **Validación:** todas las entradas de la API se validan con Pydantic.

## Configuración del servidor (`server/config.json`)

| Campo | Default | Descripción |
|---|---|---|
| `port` | 8443 | Puerto del servidor |
| `enroll_key` | aleatoria | Clave para registrar agentes nuevos |
| `admin_user` / `admin_password` | admin / aleatoria | Acceso a la interfaz |
| `offline_after_seconds` | 20 | Tiempo sin señal para marcar un equipo como desconectado |
| `metrics_retention_hours` | 24 | Historial de métricas que se conserva |
| `max_file_mb` | 1024 | Tamaño máximo por archivo |

## Solución de problemas

| Síntoma | Causa probable |
|---|---|
| `CERTIFICATE_VERIFY_FAILED` en el agente | Falta `--ca cert.pem`, o el certificado no incluye la IP que usas (regenéralo) |
| El agente reintenta y nunca conecta | Firewall del servidor, IP equivocada, o VM en modo NAT en vez de puente |
| "El servidor rechazó este equipo" | Se revocó el equipo o se borró `server/data`: vuelve a registrarlo con `--key` |
| El navegador no entra | Usa `https://` y acepta el certificado autofirmado |

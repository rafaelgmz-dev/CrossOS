# Protocolo de comunicación de CrossOS

## Canales

| Canal | Quién inicia | Uso |
|---|---|---|
| `POST /api/agents/enroll` (HTTPS) | Agente | Registro único con la clave de enrolamiento; devuelve `agent_id` y `token` |
| `WSS /ws/agent` | Agente | Canal permanente: identificación, métricas, solicitudes y respuestas |
| `PUT/GET /api/transfers/{id}/data` (HTTPS) | Agente | Contenido de los archivos (con token de un solo uso) |
| `/api/*` (HTTPS) | Navegador | API REST de la interfaz (requiere sesión) |
| `WSS /ws/ui` | Navegador | Actualizaciones en vivo hacia la interfaz |

Todas las conexiones salen del agente hacia el servidor, así los equipos
cliente no necesitan abrir puertos.

## Mensajes del WebSocket del agente

Todos son JSON con un campo `type` y una marca de tiempo `ts` (UTC, ISO 8601).

**Agente → Servidor**

| type | Campos | Descripción |
|---|---|---|
| `hello` | `agent_id`, `token`, `info` | Primer mensaje. `info` trae SO, CPU, RAM, discos y red |
| `metrics` | `data` | Cada 5 s: CPU %, por núcleo, RAM, swap, discos, red (B/s), nº de procesos |
| `response` | `request_id`, `ok`, `data` / `error` | Respuesta a una solicitud del servidor |
| `transfer_result` | `transfer_id`, `stage` (`send`/`receive`), `ok`, `sha256`, `saved_as` / `error` | Resultado de una transferencia |

**Servidor → Agente** (lista blanca; el agente ignora cualquier otro tipo)

| type | Campos | Respuesta esperada |
|---|---|---|
| `welcome` | `agent_id` | — (confirma la autenticación) |
| `get_system_info` | `request_id` | `response` con la misma estructura que `hello.info` |
| `get_processes` | `request_id` | `response` con la lista de procesos |
| `list_shared` | `request_id` | `response` con los archivos de `compartido` |
| `send_file` | `transfer_id`, `filename`, `path`, `token` | Sube el archivo y envía `transfer_result` |
| `receive_file` | `transfer_id`, `filename`, `size`, `sha256`, `path`, `token` | Descarga, verifica y envía `transfer_result` |

Códigos de cierre: `4001` autenticación rechazada, `4002` conexión reemplazada
por una nueva del mismo agente.

Ejemplo:

```json
{"type": "metrics", "ts": "2026-12-04T07:30:00+00:00", "agent_id": "e04ace056461",
 "data": {"cpu_percent": 23.5, "ram": {"total": 16e9, "used": 6.1e9, "percent": 38.1},
          "disk_main": "C:\\", "disk_main_percent": 61.0,
          "net": {"up_bps": 1200, "down_bps": 54000}, "process_count": 212}}
```

## Flujo de una transferencia

```
Admin ──POST /api/transfers──► Servidor               estado: pendiente
Servidor ──send_file──► Agente A
Agente A: calcula SHA-256 del archivo
Agente A ──PUT /data (X-Content-SHA256)──► Servidor   estado: subiendo
Servidor: recalcula SHA-256 mientras recibe; si no coincide → fallida
                                                      estado: en_servidor
Servidor ──receive_file (sha256 esperado)──► Agente B estado: entregando
Agente B ──GET /data──► descarga a archivo temporal .part
Agente B: recalcula SHA-256
   ├─ coincide → sanea el nombre, evita sobrescribir, renombra → transfer_result ok
   └─ no coincide → borra el temporal → transfer_result con error
Servidor: compara de nuevo el hash reportado          estado: completada / fallida
```

El hash se verifica tres veces: lo calcula el origen, el servidor lo comprueba
al recibir y el destino lo comprueba al descargar.

## Diferencias entre Windows y Linux que maneja el sistema

| Aspecto | Windows | Linux | Cómo lo resuelve CrossOS |
|---|---|---|---|
| Versión del SO | `platform.win32_ver()`, edición | `/etc/os-release` | `collectors.os_info()` |
| Modelo de CPU | Registro `HKLM\HARDWARE\...\CentralProcessor\0` | `/proc/cpuinfo` | `collectors.cpu_model()` |
| ID de la máquina | `MachineGuid` en el registro | `/etc/machine-id` | Hash SHA-256, nunca se envía el ID real |
| Disco principal | Unidad del sistema (`C:\`) | Raíz (`/`) | `collectors.main_disk_path()` |
| Separador de rutas | `\` | `/` | `pathlib` en todo el código |
| Nombres de archivo | Prohíbe `<>:"/\|?*`, `CON`, `NUL`… | Solo prohíbe `/` | Se aplican siempre las reglas de Windows |
| Usuario de un proceso | `AccessDenied` sin privilegios | Visible para todos | Se reporta `null` y se cuenta |
| Carga del sistema | No existe | `getloadavg()` | Solo se envía en Linux |
| Fin de línea | CRLF | LF | Los archivos se transfieren en binario, sin conversión |

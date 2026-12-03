# Asteria Tracker

Tracker de escritorio independiente para **Valorant** construido con **Python + Edge WebView2 (`pywebview`) + HTML/CSS/JS Vanilla**, con diseño **Framed Dark / Light**, iconos oficiales de rangos/agentes/mapas y detección en vivo en modo **solo lectura**.

## Características principales

- **Partida en Vivo:** Detección automática en **Lobby / Cola**, **Selección de Agente**, **Partida en Curso**, **Campo de Tiro / Entrenamiento** y **todos los modos oficiales** (Competitivo, Normal, Swiftplay, Spike Rush, Deathmatch, Team Deathmatch, Escaramuza / Skirmish, Escalada, Replicación, Pelea de Nieve, Retake, Knockout, Gauntlet y Partidas Personalizadas).
- **Análisis de sala y parties:** Rango actual, peak rank, récord del acto, forma reciente (últimas 5 partidas), rango promedio por equipo y detección de parties.
- **Mis Stats y Buscador de Jugadores:** KPIs, distribución de impactos (cabeza / cuerpo / piernas), gráfica interactiva de tendencia de RR, mejores agentes/mapas e historial filtrable por modo y acto.
- **Discord Rich Presence:** Integración no bloqueante con branding de Asteria Tracker, estado en vivo (Lobby, Selección, En Partida, rango y marcador opcional) y **apagado automático cuando Valorant no está abierto**.
- **Personalización:** Interfaz bilingüe (**Español / Inglés**), tema oscuro/claro, paletas de acento personalizables y modo vista previa/demo.

## Seguridad y Vanguard

Asteria Tracker funciona como una ventana independiente de escritorio (Edge WebView2):
- **Sin overlay ni inyección** en DirectX/Vulkan ni en el proceso de Valorant.
- **Cero acceso** a `C:\Riot Games\VALORANT`, `ShooterGame.log` o memoria del juego.
- **Solo lectura** sobre la API local de Riot Client (`%LOCALAPPDATA%\Riot Games\Riot Client\Config\lockfile`).
- **Sin automatización:** nunca envía acciones de selección/instalock ni modifica paquetes.

## Cómo ejecutarlo

### Opción 1: Ejecutable portable (Windows)
Descarga `AsteriaTracker.exe` desde la sección **Releases** del repositorio y ábrelo directamente.

### Opción 2: Desde el código fuente
Requisitos: **Python 3.12** en Windows (con Edge WebView2).

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Atajos incluidos:
- **Sin ventana de consola:** doble clic en `AsteriaTracker.vbs`.
- **Con consola o flags (`--web`, `--check`):** ejecuta `AsteriaTracker.bat`.

## Compilar `.exe` y correr pruebas

```powershell
# Pruebas unitarias
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Compilar ejecutable en dist\AsteriaTracker.exe
.\build_exe.bat
```

## Opcional: API Key gratuita de HenrikDev

Para buscar cualquier jugador (`Nombre#TAG`), revelar nombres en modo streamer o consultar tus estadísticas con Valorant cerrado:
1. Abre **Ajustes → HenrikDev API**.
2. Consigue una clave gratuita en el Discord oficial de HenrikDev (`discord.gg/X3GaVkX2YN`, canal `#get-a-key`, opción `VALORANT (Basic Key)`).
3. Pégala en Asteria Tracker y pulsa **Probar** y **Guardar**.

# Local mirror diagnostics

Admins can open the browser timeline while mirroring to see connection and first-frame events, playback status, errors, the active media route, and WebRTC fallback reasons. Entries stay in browser memory and are scoped to the selected device.

The timeline does not collect touch activity, per-frame data, raw control messages, or API requests. Playback health entries reuse the existing stats interval and are rate limited. Exports contain only summary events and the current route.

Playback, touch control, quality feedback, WebRTC and WebSocket fallback, and audio/video recording continue to use the existing media paths.

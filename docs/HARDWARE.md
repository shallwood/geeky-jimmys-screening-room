# Hardware and capacity

The project has no benchmarked minimum CPU, RAM or viewer count. Start with the actual media and network you plan to use.

| Role | Requirements and considerations |
| --- | --- |
| Booth and console | Linux, Docker Engine with Compose v2 or newer, readable media and writable working storage. Headless operation is supported. |
| Storage | Room for originals, prepared files and in-progress conversions. Keep several GiB free beyond expected output. The booth checks a 3 GiB reserve during conversion. |
| Optional Intel graphics | The supplied overlay maps /dev/dri/renderD128 and selects i965 for VA-API H.264 encoding. Run the hardware test on your own host. |
| Optional Mac | Python 3.11+, FFmpeg and FFprobe. VideoToolbox can accelerate encoding. HTTPS jobs need temporary space for input, output and a 3 GiB reserve. |
| Viewer | A modern browser with compatible video and audio decoding, HTTPS and JavaScript. No dedicated client is required. |

## Development experience

A headless Intel Celeron N2930 host with 8 GB RAM has served multiple simultaneous browser viewers during development. Its Intel H.264 encoder passed the booth hardware test. Apple Silicon Macs were used for conversion. These observations are examples, not capacity guarantees.

## Estimate outbound traffic

Each viewer receives a separate stream. Four remote viewers averaging 5 Mbps each need about 20 Mbps of sustained outbound media traffic. Allow extra capacity for startup bursts, seeking and other traffic. Worker transfers on the same LAN also consume local bandwidth.

Try one viewer, then add viewers one at a time. Watch CPU, memory, outbound rate and buffering over several minutes. Container CPU is expressed relative to one core and can exceed 100%. Compare steady playback with an active conversion. Compatible direct playback usually needs much less processing than video encoding.

import requests
from requests.auth import HTTPDigestAuth
from multipart.multipart import parse_form
from io import BytesIO
import os
import time
from pathlib import Path
import shutil
import threading

SAVE_DIR = Path("stream_output")
SAVE_DIR.mkdir(exist_ok=True)

username = "admin"
password = "Hcm@2025"
camera_ips = ["192.168.10.72", "192.168.10.73", "192.168.10.74"]  # Add more IPs as needed
buffers = {
    ip: {"xml": None, "images": [], "picNum": 0}
    for ip in camera_ips
}
def make_handlers(camera_ip: str):
    def on_field(field):
        field_name = field.field_name.decode(errors="ignore") if field.field_name else b"(none)"
        print(f"[{camera_ip}] FIELD: {field_name}: {field.value[:100]!r}")

    def on_file(file):
        ts = time.strftime("%Y%m%d-%H%M%S")
        millis = int(time.time() * 1000) % 1000
        field = file.field_name.decode(errors="ignore") if file.field_name else "unknown"
        name = file.file_name.decode(errors="ignore") if file.file_name else "unnamed"
        
        if "heartBeat" in name:
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            print(f"[{ts}]: [{camera_ip}] Received heartbeat")
            return

        ext = Path(name).suffix or ".bin"
        ip_folder = SAVE_DIR / camera_ip.replace(".", "_")
        ip_folder.mkdir(exist_ok=True)
        filename = ip_folder / f"{ts}-{millis}-{field}{ext}"

        print(f"[{camera_ip}] Saving to {filename}")

        file.file_object.seek(0)
        content = file.file_object.read()
        

        with open(filename, "wb") as f:
            shutil.copyfileobj(file.file_object, f)

    return on_field, on_file

def stream_camera(camera_ip):
    url = f"http://{camera_ip}/ISAPI/Event/notification/alertStream"
    on_field, on_file = make_handlers(camera_ip)

    while True:
        try:
            with requests.get(url, auth=HTTPDigestAuth(username, password), stream=True, timeout=60) as response:
                content_type = response.headers.get("Content-Type", "")
                print(f"[{camera_ip}] Content-Type: {content_type}")
                
                if "boundary=" not in content_type:
                    raise ValueError("No boundary in Content-Type")

                boundary = content_type.split("boundary=")[-1].strip().strip('"')

                headers = {
                    "Content-Type": f"multipart/form-data; boundary={boundary}".encode("utf-8")
                }

                parse_form(
                    headers=headers,
                    input_stream=response.raw,
                    on_field=on_field,
                    on_file=on_file,
                    chunk_size=128
                )

        except KeyboardInterrupt:
            print(f"[{camera_ip}] Interrupted")
            break
        except Exception as e:
            print(f"[{camera_ip}] Connection lost: {e} — retrying in 10s")
            time.sleep(10)

threads = []
for ip in camera_ips:
    t = threading.Thread(target=stream_camera, args=(ip,), name=f"Cam-{ip}")
    t.start()
    threads.append(t)

for t in threads:
    t.join()


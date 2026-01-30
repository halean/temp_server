import os
import re
import shutil
import threading
import time
from io import BytesIO
from pathlib import Path
from time import sleep

import jwt
import requests
from multipart.multipart import parse_form
from requests.auth import HTTPDigestAuth

SAVE_DIR = Path("/media/images_storage")
SAVE_DIR.mkdir(exist_ok=True)
SECRET_KEY = "the_best_of_wishes"  # Change this in production
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 600
username = "admin"
password = "Hcm@2025"
endpoint_urls = ["http://192.168.10.23:8112/anpr/anpr-event"]
camera_ips = ["192.168.10.72", "192.168.10.73", "192.168.10.74"]

# 1) Pre‑create your buffers so there's no race on defaultdict
buffers = {
    ip: {"picNum": 0, "xml_file": None, "image_files": []}
    for ip in camera_ips
}

def extract_pic_num_from_file(xml_path: Path) -> int:
    with open(xml_path, "rb") as f:
        data = f.read()
    m = re.search(rb"<picNum>\s*(\d+)\s*</picNum>", data)
    return int(m.group(1)) if m else 0

def make_handlers(camera_ip: str):
    def on_field(field):
        # exactly your original
        field_name = field.field_name.decode(errors="ignore") if field.field_name else b"(none)"
        # print(f"[{camera_ip}] FIELD: {field_name}: {field.value[:100]!r}")

    def on_file(file):
        ts = time.strftime("%Y%m%d-%H%M%S")
        millis = int(time.time() * 1000) % 1000
        field = file.field_name.decode(errors="ignore") if file.field_name else "unknown"
        name = file.file_name.decode(errors="ignore") if file.file_name else "unnamed"
        if "heartBeat" in name:
            ts2 = time.strftime("%Y-%m-%d %H:%M:%S")
            #print(f"[{ts2}]: [{camera_ip}] Received heartbeat")
            return

        ext = Path(name).suffix or ".bin"
        ip_folder = SAVE_DIR / camera_ip.replace(".", "_")
        ip_folder.mkdir(exist_ok=True)
        filename = ip_folder / f"{ts}-{millis}-{field}{ext}"

        print(f"[{camera_ip}] Saving to {filename}")
        file.file_object.seek(0)
        with open(filename, "wb") as f:
            shutil.copyfileobj(file.file_object, f)

        # --- buffer the path ---
        buf = buffers[camera_ip]
        if ext.lower() == ".xml":
            buf["xml_file"] = filename
            buf["picNum"] = extract_pic_num_from_file(filename)
            buf["image_files"] = []
            print(f"[{camera_ip}] Parsed picNum={buf['picNum']} from {filename.name}")
        else:
            buf["image_files"].append({"fn": filename, "name":name})
            print(f"[{camera_ip}] Buffered image {len(buf['image_files'])}/{buf['picNum']}")
            

        # --- trigger submit when ready ---
        if buf["xml_file"] and len(buf["image_files"]) >= buf["picNum"]:
            submit_payload(camera_ip)

    return on_field, on_file

def submit_payload(camera_ip: str):
    

    buf = buffers[camera_ip]
    # only proceed when we have exactly two images
    if len(buf["image_files"]) != 2:
        print(f"[{camera_ip}] Skipping submit: expected 2 images, got {len(buf['image_files'])}")
        # if you want to clear out this “partial” batch so you don’t retry forever:
        buf["xml_file"]   = None
        buf["image_files"] = []
        return
    
    # group id just for logging/folders
    ts = time.strftime("%Y%m%d-%H%M%S")
    millis = int(time.time() * 1000) % 1000
    group_id = f"{ts}-{millis}"
    ip_folder = SAVE_DIR / camera_ip.replace(".", "_") / group_id
    ip_folder.mkdir(parents=True, exist_ok=True)

    # 1) Move xml & images into a timestamped subfolder
    xml_src = buf["xml_file"]
    xml_dst = ip_folder / xml_src.name
    xml_src.rename(xml_dst)
    print(f"[{camera_ip}] Moved XML → {xml_dst.resolve()}")

    image_paths = []
    names = []
    for info in buf["image_files"]:
        path = info["fn"]
        name = info["name"]
        dst = ip_folder / path.name
        path.replace(dst)
        image_paths.append(dst)
        names.append(name)
        print(f"[{camera_ip}] Moved image → {dst.resolve()}")

    # 2) Build your files list exactly like your “lazy” code
    files = [
        ("anpr_xml", open(xml_dst, "rb"))
    ]
    # assume at least two images; adapt if picNum≠2
    files.append(("image", (names[0], open(image_paths[0], "rb"), "image/jpeg")))
    files.append(("image", (names[1], open(image_paths[1], "rb"), "image/jpeg")))
    now = int(time.time())

    # 3) Post
    payload = {
        "sub": camera_ip,
        "iat": now - 30,
        "exp": now + 300,  # token valid for 5 minutes
        "role": "anpr_device"
    }
    token = jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

    headers = {
        "Authorization": f"Bearer {token}"
    }

    try:
        for endpoint_url in endpoint_urls:
            print(f"[{camera_ip}] Posting group {group_id}…")
            resp = requests.post(endpoint_url, files=files, headers=headers)
            print(f"[{camera_ip}] Status: {resp.status_code} → {resp.text}")
            resp.raise_for_status()
            for entry in files:
                val = entry[1]
                if hasattr(val, "seek"):
                    val.seek(0)
                elif isinstance(val, tuple):
                    val[1].seek(0)
    except Exception as e:
        print(f"[{camera_ip}] Submission failed: {e}")
    finally:
        # close handles
        for entry in files:
            val = entry[1]
            if hasattr(val, "close"):
                val.close()
            elif isinstance(val, tuple):
                val[1].close()
        # reset buffer
        buffers[camera_ip] = {"picNum": 0, "xml_file": None, "image_files": []}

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


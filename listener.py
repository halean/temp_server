import uvicorn
from fastapi import FastAPI, Request, Response, Header
from typing import Optional, List, Dict, Any
import logging
import xml.etree.ElementTree as ET
from datetime import datetime
import os
import shutil
# Using standard library 'email' package for multipart parsing
from email import message_from_bytes
from email.message import Message # Specifically needed for type hint
from email.policy import default as default_policy
import io # To wrap bytes for message_from_bytes

# --- Configuration ---
# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Define directories (create them if they don't exist)
RAW_SAVE_DIR = "received_raw_events" # Directory to save the entire raw POST data
PROCESSED_IMG_DIR = "received_processed_images" # Directory to save extracted images
os.makedirs(RAW_SAVE_DIR, exist_ok=True)
os.makedirs(PROCESSED_IMG_DIR, exist_ok=True)
# --- End Configuration ---

# Create FastAPI app instance
app = FastAPI()

@app.post("/isapi/events")
async def handle_isapi_event_save_and_process(request: Request, content_type: Optional[str] = Header(None)):
    """
    Listens for POST requests from Hikvision devices.
    1. Saves the entire raw request body to RAW_SAVE_DIR with a timestamp.
    2. Attempts to parse the body as multipart/form-data, extract XML and images.
    3. Saves extracted images to PROCESSED_IMG_DIR with timestamps.
    """
    event_xml_str = None
    image_parts: List[Dict[str, Any]] = []
    now = datetime.now() # Get timestamp early for consistent naming
    timestamp_str = now.strftime("%Y%m%d_%H%M%S_%f")

    try:
        # --- 1. Read and Save Raw Request Body ---
        body_bytes = await request.body()
        logger.info(f"Received request. Content-Type: {content_type}, Size: {len(body_bytes)} bytes")

        # Determine raw file extension
        if content_type and 'multipart/form-data' in content_type: raw_ext = '.multipart'
        elif content_type and 'application/xml' in content_type: raw_ext = '.xml'
        elif content_type and 'application/json' in content_type: raw_ext = '.json'
        else: raw_ext = '.bin'

        raw_filename = f"raw_event_{timestamp_str}{raw_ext}"
        raw_save_path = os.path.join(RAW_SAVE_DIR, raw_filename)

        try:
            with open(raw_save_path, 'wb') as f:
                f.write(body_bytes)
            logger.info(f"Saved raw data to: {raw_save_path}")
        except Exception as raw_save_err:
            logger.error(f"Failed to save raw data to {raw_save_path}: {raw_save_err}")
            # Continue processing even if raw save fails? Or return error? Decide based on need.
        # --- End Raw Save ---


        # --- 2. Attempt to Parse and Process Body ---
        if content_type and content_type.startswith("multipart/form-data"):
            logger.info("Attempting to parse body as multipart/form-data...")
            # --- Manual Multipart Parsing using 'email' package ---
            try:
                headers_bytes = f"Content-Type: {content_type}\r\n\r\n".encode('utf-8')
                message_body = io.BytesIO(headers_bytes + body_bytes)
                msg = message_from_bytes(message_body.read(), policy=default_policy)

                if msg.is_multipart():
                    for part in msg.iter_parts():
                        part_content_type = part.get_content_type()
                        part_filename = part.get_filename()
                        part_name = part.get_param('name', header='content-disposition')

                        logger.debug(f"Part name: {part_name}, filename: {part_filename}, content_type: {part_content_type}")

                        is_xml_part = (part_name and 'anpr.xml' in part_name.lower()) or \
                                      (part_filename and 'anpr.xml' in part_filename.lower())
                        is_image_part = part_content_type.startswith("image/")

                        if is_xml_part:
                            logger.info(f"Identified XML part: name='{part_name}', filename='{part_filename}'")
                            part_payload_bytes = part.get_payload(decode=True)
                            try:
                                event_xml_str = part_payload_bytes.decode('utf-8')
                                logger.info("Decoded XML content.")
                            except Exception as decode_err:
                                logger.error(f"Failed to decode XML part content: {decode_err}")
                                event_xml_str = None

                        elif is_image_part:
                            logger.info(f"Identified Image part: name='{part_name}', filename='{part_filename}', content_type='{part_content_type}'")
                            part_payload_bytes = part.get_payload(decode=True)
                            image_parts.append({
                                "name": part_name,
                                "filename": part_filename,
                                "content_type": part_content_type,
                                "data": part_payload_bytes
                            })
                        else:
                            logger.warning(f"Ignoring part: name='{part_name}', filename='{part_filename}', content_type='{part_content_type}'")
                else:
                    logger.error("Parsing Error: Message header indicates multipart, but body structure is not.")
                    # Cannot process further if parsing fails

            except Exception as parse_err:
                logger.error(f"Error during multipart parsing: {parse_err}", exc_info=True)
                # Cannot process further if parsing fails
        elif content_type and ('application/xml' in content_type or 'text/xml' in content_type):
             logger.info("Content-Type suggests plain XML, attempting to decode.")
             try:
                 event_xml_str = body_bytes.decode('utf-8')
                 logger.info("Decoded plain XML body.")
             except Exception as decode_err:
                 logger.error(f"Failed to decode plain XML body: {decode_err}")
                 event_xml_str = None
        else:
            logger.warning(f"Content-Type '{content_type}' is not 'multipart/form-data' or XML. Skipping detailed processing.")
        # --- End Parsing Attempt ---


        # --- 3. Process Extracted Data ---
        # (This section only runs if parsing was attempted and might have yielded results)
        processing_successful = False
        if event_xml_str:
            logger.info(f"Processing Event XML:\n{event_xml_str}")
            try:
                root = ET.fromstring(event_xml_str)
                plate_node = root.find('.//{http://www.hikvision.com/ver20/XMLSchema}ANPR/{http://www.hikvision.com/ver20/XMLSchema}licensePlate')
                event_type_node = root.find('.//{http://www.hikvision.com/ver20/XMLSchema}eventType')

                if event_type_node is not None and event_type_node.text == 'ANPR' and plate_node is not None:
                    license_plate = plate_node.text
                    logger.info(f"Extracted License Plate: {license_plate}")
                    processing_successful = True # Mark as successful if plate found
                else:
                     logger.info("XML parsed, but ANPR license plate not found or eventType is not ANPR.")
                     processing_successful = True # XML was parsed, even if not the target event

            except ET.ParseError as xml_err:
                logger.error(f"Failed to parse XML: {xml_err}")
            except Exception as e:
                 logger.error(f"Error processing XML data: {e}")

        if image_parts:
            # Use the same timestamp generated earlier
            for img_part in image_parts:
                logger.info(f"Processing image: '{img_part.get('filename', 'unknown')}' from part name '{img_part.get('name', 'unknown')}' ({len(img_part['data'])} bytes)")
                original_filename = img_part.get('filename') or img_part.get('name') or 'unknown_image'
                safe_original_filename = "".join(c if c.isalnum() or c in ('-', '_', '.') else '_' for c in original_filename)
                base, ext = os.path.splitext(safe_original_filename)

                if not ext:
                    if img_part.get('content_type') == 'image/jpeg': ext = '.jpg'
                    elif img_part.get('content_type') == 'image/png': ext = '.png'
                    else: ext = '.bin'
                    if '.' in base and len(ext) > 1:
                        new_filename = f"{safe_original_filename}_{timestamp_str}"
                    else:
                        new_filename = f"{base}_{timestamp_str}{ext}"
                else:
                    new_filename = f"{base}_{timestamp_str}{ext}"

                processed_save_path = os.path.join(PROCESSED_IMG_DIR, new_filename)

                try:
                    with open(processed_save_path, 'wb') as f:
                        f.write(img_part['data'])
                    logger.info(f"Saved processed image to: {processed_save_path}")
                    processing_successful = True # Mark as successful if images are saved
                except Exception as save_err:
                    logger.error(f"Failed to save processed image {new_filename}: {save_err}")
            # --- End Image Saving ---

        # Determine final status message
        if processing_successful:
            status_msg = '{"status": "received_saved_raw_processed"}'
        else:
             status_msg = '{"status": "received_saved_raw_processing_failed"}'


        return Response(content=status_msg, status_code=200, media_type="application/json")

    except Exception as e:
        logger.error(f"Critical error in ISAPI event handler: {e}", exc_info=True)
        return Response(content='{"status": "critical_error"}', status_code=500, media_type="application/json")


if __name__ == "__main__":
    print("To run this app, use the command:")
    print("uvicorn main:app --host 0.0.0.0 --port 8000 --reload")
    print(f"Raw event data will be saved in '{RAW_SAVE_DIR}'.")
    print(f"Extracted images will be saved in '{PROCESSED_IMG_DIR}'.")
    print("Configure camera's HTTP Host to send events to http://<your_server_ip>:8000/isapi/events")
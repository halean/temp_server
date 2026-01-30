import glob
fns = glob.glob("./received_raw_events/*")


import email
from email import policy
from email.parser import BytesParser
import xml.etree.ElementTree as ET
import csv
from pathlib import Path

def extract_fields(fn):
    multipart_file_path = Path(fn)
    # Step 1: Load your raw multipart form-data as bytes (from file, clipboard, etc.)
    raw_body = multipart_file_path.read_bytes()

    # Try to detect the boundary by finding the first boundary marker
    lines = raw_body.split(b'\n')
    first_boundary_line = next((line for line in lines if line.strip().startswith(b'--')), None)

    # Extract the boundary string without the leading '--'
    if first_boundary_line:
        boundary = first_boundary_line.strip()[2:]
    else:
        raise ValueError("Could not detect boundary in multipart body.")

    # Construct a synthetic MIME header using the detected boundary
    fake_header = (
        b"Content-Type: multipart/form-data; boundary=" + boundary + b"\r\n"
        b"MIME-Version: 1.0\r\n\r\n"
    )

    # Enforce CRLF line endings
    full_content = fake_header + raw_body# .replace(b'\n', b'\r\n')

    # Parse using email.parser
    msg = BytesParser(policy=policy.default).parsebytes(full_content)
    is_multipart = msg.is_multipart()
    assert is_multipart
    xml_content = None
    # Step 3: Extract XML and images from MIME parts
    for part in msg.iter_parts():
        content_disposition = part.get_content_disposition()
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()

        if part.get_content_type() == "application/xml" and filename == "anpr.xml":
            xml_content = part.get_content()
        
    if xml_content is None:
        print(fn)
        return None
    # Guard: If XML not found
    
        
        
        #raise ValueError("No anpr.xml found in multipart data.")

    # Step 4: Parse XML
    namespace = {'ns': 'http://www.isapi.org/ver20/XMLSchema'}
    root = ET.fromstring(xml_content)

    # Step 5: Extract fields of interest
    data = {
        "ipAddress": root.findtext("ns:ipAddress", namespaces=namespace),
        "dateTime": root.findtext("ns:dateTime", namespaces=namespace),
        "eventType": root.findtext("ns:eventType", namespaces=namespace),
        "channelName": root.findtext("ns:channelName", namespaces=namespace),
        "licensePlate": root.find("ns:ANPR/ns:licensePlate", namespaces=namespace).text,
        "country": root.find("ns:ANPR/ns:country", namespaces=namespace).text,
        "confidenceLevel": root.find("ns:ANPR/ns:confidenceLevel", namespaces=namespace).text,
        "plateColor": root.find("ns:ANPR/ns:plateColor", namespaces=namespace).text,
        "vehicleType": root.find("ns:ANPR/ns:vehicleType", namespaces=namespace).text,
        "vehicleColor": root.find("ns:ANPR/ns:vehicleInfo/ns:color", namespaces=namespace).text,
        "vehicleSpeed": root.find("ns:ANPR/ns:vehicleInfo/ns:speed", namespaces=namespace).text,
        "violationStatus": root.find("ns:ANPR/ns:illegalInfo/ns:illegalName", namespaces=namespace).text,
    }
    # Extract character-level confidence values from the XML
    plate_char_believe_text = root.findtext("ns:ANPR/ns:plateCharBelieve", namespaces=namespace)

    # Parse it into a list of integers (if available)
    if plate_char_believe_text:
        try:
            plate_char_confidence = [int(x) for x in plate_char_believe_text.split(',')]
        except ValueError:
            plate_char_confidence = ["Invalid format"]
    else:
        plate_char_confidence = []

    # Add to the data dictionary
    data["plateCharBelieve"] = plate_char_confidence
    return data
for_df = []
import pandas as pd
for fn in fns:

    for_df.append(extract_fields(fn))
df = pd.DataFrame([x for x in for_df if x is not None])
print(df)
df.to_csv("./events.csv")
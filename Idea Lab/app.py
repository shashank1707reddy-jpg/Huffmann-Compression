import os
import subprocess
import uuid
import heapq
from flask import Flask, request, send_file, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

UPLOAD_FOLDER = 'temp_files'
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def get_temp_path(extension=""):
    return os.path.join(UPLOAD_FOLDER, f"{uuid.uuid4()}{extension}")

# Helper: Generates a live Huffman Code mapping of any file's bytes for our UI Console
def generate_live_huffman_codes(data):
    if not data:
        return {}
    
    # Calculate byte frequencies
    freq = {}
    for byte in data:
        freq[byte] = freq.get(byte, 0) + 1
        
    # Build tree structure
    heap = [[weight, [symbol, ""]] for symbol, weight in freq.items()]
    heapq.heapify(heap)
    while len(heap) > 1:
        lo = heapq.heappop(heap)
        hi = heapq.heappop(heap)
        for pair in lo[1:]:
            pair[1] = '0' + pair[1]
        for pair in hi[1:]:
            pair[1] = '1' + pair[1]
        heapq.heappush(heap, [lo[0] + hi[0]] + lo[1:] + hi[1:])
        
    # Translate to human readable symbols
    codes = {}
    if heap:
        for pair in heap[0][1:]:
            byte_val = pair[0]
            code_str = pair[1]
            if 32 <= byte_val <= 126:
                char_repr = f"'{chr(byte_val)}'"
            else:
                char_repr = f"0x{byte_val:02X}"
            codes[char_repr] = code_str
            
    # Sort by code length
    return dict(sorted(codes.items(), key=lambda x: len(x[1])))

@app.route('/')
def home():
    return send_file('index.html')

@app.route('/analyze', methods=['POST'])
def analyze():
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
        
    # Read raw bytes to run analysis
    file_bytes = file.read()
    original_size = len(file_bytes)
    
    if original_size == 0:
        return jsonify({'error': 'File is empty'}), 400
        
    # Generate mapping and counts
    huffman_codes = generate_live_huffman_codes(file_bytes)
    unique_chars = len(set(file_bytes))
    
    return jsonify({
        'originalSize': original_size,
        'uniqueCharacters': unique_chars,
        'huffmanCodes': huffman_codes
    })

@app.route('/compress', methods=['POST'])
def compress():
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400

    # Retain the original file extension (PDF, Docx, etc) to process
    _, ext = os.path.splitext(file.filename)
    input_path = get_temp_path(ext)
    file.save(input_path)
    
    compressed_path = get_temp_path(".bin")
    
    try:
        command = ["huffman_project.exe", "-c", input_path, compressed_path]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        
        if os.path.exists(compressed_path):
            return send_file(compressed_path, as_attachment=True, download_name=f"{file.filename}.huff")
        else:
            return jsonify({'error': 'Compression failed. Executable did not write output.', 'details': result.stderr}), 500

    except subprocess.CalledProcessError as e:
        return jsonify({'error': 'C program crashed or exited with error', 'details': e.stderr or e.stdout}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        if os.path.exists(input_path):
            os.remove(input_path)

@app.route('/decompress', methods=['POST'])
def decompress():
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400

    compressed_path = get_temp_path(".bin")
    file.save(compressed_path)
    
    # Decompressed output file (assumed back to normal)
    decompressed_path = get_temp_path(".output")
    
    try:
        command = ["huffman_project.exe", "-d", compressed_path, decompressed_path]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        
        if os.path.exists(decompressed_path):
            return send_file(decompressed_path, as_attachment=True, download_name="restored_file")
        else:
            return jsonify({'error': 'Decompression failed. Executable did not write output.', 'details': result.stderr}), 500

    except subprocess.CalledProcessError as e:
        return jsonify({'error': 'C program crashed or exited with error', 'details': e.stderr or e.stdout}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        if os.path.exists(compressed_path):
            os.remove(compressed_path)

if __name__ == '__main__':
    app.run(port=5000, debug=True)
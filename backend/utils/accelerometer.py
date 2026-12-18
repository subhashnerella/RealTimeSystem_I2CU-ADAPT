"""
Utility module for converting .gt3x files to CSV format
"""
import os
import csv
import zipfile
import struct
from datetime import datetime
import logging

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False

# Set up logging
logger = logging.getLogger(__name__)

def convert_gt3x_to_csv(gt3x_file_path: str, output_csv_path: str = None):
    """
    Convert a .gt3x file to CSV format
    
    Args:
        gt3x_file_path: Path to the input .gt3x file
        output_csv_path: Path where CSV will be saved. If None, saves in same directory as input file with .csv extension
    
    Returns:
        bool: True if conversion successful, False otherwise
    """
    if not os.path.exists(gt3x_file_path):
        logger.error(f"Input file not found: {gt3x_file_path}")
        return False
    
    # If output path not specified, use same directory as input with .csv extension
    if output_csv_path is None:
        base_name = os.path.splitext(gt3x_file_path)[0]
        output_csv_path = f"{base_name}.csv"
    
    try:
        logger.info(f"Converting .gt3x file to CSV: {gt3x_file_path}")
        
        # .gt3x files are ZIP archives
        with zipfile.ZipFile(gt3x_file_path, 'r') as zip_ref:
            # Extract info.txt for metadata
            info_data = {}
            if 'info.txt' in zip_ref.namelist():
                with zip_ref.open('info.txt') as f:
                    for line in f:
                        line = line.decode('utf-8').strip()
                        if ':' in line:
                            key, value = line.split(':', 1)
                            info_data[key.strip()] = value.strip()
            
            # Read log.bin (binary accelerometer data)
            if 'log.bin' not in zip_ref.namelist():
                logger.error("log.bin not found in .gt3x file")
                return False
            
            logger.info("Reading accelerometer data...")
            with zip_ref.open('log.bin') as f:
                binary_data = f.read()
            
            # Parse binary data
            # Each sample is 3 bytes: x, y, z (signed 8-bit integers)
            num_samples = len(binary_data) // 3
            logger.info(f"Found {num_samples} samples")
            
            x_values = []
            y_values = []
            z_values = []
            
            # Get scale factor from info.txt or use default
            scale_factor = float(info_data.get('Acceleration Scale', 341))
            
            # Use tqdm for progress bar if available
            sample_range = range(num_samples)
            if TQDM_AVAILABLE:
                sample_range = tqdm(sample_range, desc="Processing samples", unit="samples")
            
            for i in sample_range:
                offset = i * 3
                if offset + 2 < len(binary_data):
                    x = struct.unpack('b', binary_data[offset:offset+1])[0]
                    y = struct.unpack('b', binary_data[offset+1:offset+2])[0]
                    z = struct.unpack('b', binary_data[offset+2:offset+3])[0]
                    
                    # Convert to g units
                    x_g = x / scale_factor
                    y_g = y / scale_factor
                    z_g = z / scale_factor
                    
                    x_values.append(x_g)
                    y_values.append(y_g)
                    z_values.append(z_g)
            
            # Get start time from info.txt or use current time
            start_time_str = info_data.get('Start Date', '')
            if start_time_str:
                try:
                    # Try different date formats
                    for fmt in ['%Y-%m-%d %H:%M:%S', '%m/%d/%Y %H:%M:%S', '%Y-%m-%d %H:%M:%S.%f']:
                        try:
                            start_time = datetime.strptime(start_time_str, fmt)
                            break
                        except ValueError:
                            continue
                    else:
                        start_time = datetime.now()
                except:
                    start_time = datetime.now()
            else:
                start_time = datetime.now()
            
            # Get sample rate from info.txt or use default
            sample_rate = 30
            if 'Sample Rate' in info_data:
                try:
                    sample_rate = int(info_data['Sample Rate'])
                except:
                    pass
            
            logger.info(f"Writing CSV file: {output_csv_path}")
            logger.info(f"Sample rate: {sample_rate} Hz")
            
            # Write to CSV
            rows_written = 0
            with open(output_csv_path, 'w', newline='') as csvfile:
                writer = csv.writer(csvfile)
                # Write header with index column (matching original format)
                writer.writerow(['', 'timestamp', 'x', 'y', 'z', 'location'])
                
                # Use tqdm for progress bar if available
                write_range = range(len(x_values))
                if TQDM_AVAILABLE:
                    write_range = tqdm(write_range, desc="Writing CSV", unit="rows")
                
                # Write data rows with index, timestamps, and location
                for i in write_range:
                    # Calculate timestamp
                    timestamp_seconds = start_time.timestamp() + i / sample_rate
                    timestamp_dt = datetime.fromtimestamp(timestamp_seconds)
                    # Format as: 2024-02-07 13:25:29.355
                    timestamp_str = timestamp_dt.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]  # Keep 3 decimal places
                    
                    # Keep full precision for x, y, z (already in g units)
                    x_val = x_values[i]
                    y_val = y_values[i]
                    z_val = z_values[i]
                    
                    # Write row with index, timestamp, xyz, location
                    writer.writerow([i, timestamp_str, x_val, y_val, z_val, 'ankle'])
                    rows_written += 1
            
            logger.info(f"Conversion successful! Rows written: {rows_written}, Output: {output_csv_path}")
            return True
    
    except Exception as e:
        logger.error(f"Error converting GT3X file: {str(e)}", exc_info=True)
        return False

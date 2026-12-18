"""
Simple test script for accelerometer processing
Accepts GT3X or CSV files
Usage: 
    python test_accel.py <path_to_gt3x_or_csv_file>
"""

import sys
import os

# Add backend to path
sys.path.insert(0, os.path.dirname(__file__))

from ai.accelerometer_pipeline import process_accelerometer_file
from utils.accelerometer import convert_gt3x_to_csv

# Input file path
input_file = r"C:\Users\Public\IhealApplications\localRecordings\2025_1112 I2CU_CART6\MOS2E45230361 (2025-12-05).csv"


def test_accelerometer(input_file_path: str):
    """Test accelerometer processing with GT3X or CSV file"""
    
    print("=" * 60)
    print("Accelerometer Processing Test")
    print("=" * 60)
    
    # Check if file exists
    if not os.path.exists(input_file_path):
        print(f"❌ File not found: {input_file_path}")
        return
    
    print(f"📁 Input file: {input_file_path}")
    
    # Check file type and convert if needed
    file_ext = os.path.splitext(input_file_path)[1].lower()
    
    if file_ext == '.gt3x':
        print("🔄 Converting GT3X to CSV...")
        # Generate CSV filename (same name, .csv extension)
        csv_file_path = os.path.splitext(input_file_path)[0] + '.csv'
        
        # Convert GT3X to CSV
        success = convert_gt3x_to_csv(input_file_path, csv_file_path)
        
        if not success:
            print("❌ Failed to convert GT3X file!")
            return
        
        print(f"✅ Converted to: {csv_file_path}")
        print()
    elif file_ext == '.csv':
        print("✅ CSV file detected, skipping conversion")
        csv_file_path = input_file_path
        print()
    else:
        print(f"❌ Unsupported file type: {file_ext}")
        print("   Please provide a .gt3x or .csv file")
        return
    
    print(f"🚀 Processing accelerometer data...")
    print()
    
    try:
        # Process the CSV file
        result = process_accelerometer_file(
            accel_file_path=csv_file_path,
            output_dir=None  # Save in same directory as CSV
        )
        
        # Display results
        print("=" * 60)
        print("✅ Processing Complete!")
        print("=" * 60)
        print(f"Output JSON: {result['output_data_file']}")
        print(f"Predictions Array: {result['predictions_array']}")
        print(f"Probabilities Array: {result['probabilities_array']}")
        print(f"Number of Windows: {result['num_windows']}")
        print()
        
        # Show output directory
        output_dir = os.path.dirname(result['output_data_file'])
        print(f"📂 All output files saved to: {output_dir}")
        
    except Exception as e:
        print("=" * 60)
        print("❌ Error!")
        print("=" * 60)
        print(f"Error: {str(e)}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    test_accelerometer(input_file)


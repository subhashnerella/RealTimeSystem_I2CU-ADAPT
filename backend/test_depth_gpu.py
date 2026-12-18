"""
Simple test script for depth pipeline with GPU acceleration
"""
import os
import sys
from datetime import datetime

# ============================================================================
# CONFIGURATION
# ============================================================================

# Path to your depth files folder (containing depth*.gz files)
DEPTH_FOLDER_PATH = r"F:\2026_0323 I2CU_CART2\04-16-2026\Depth\2026-04-16_05-42-39"

# Output directory for processed results
OUTPUT_DIR = r"F:\2026_0323 I2CU_CART2\04-16-2026\ProcessedOutputs"

# ============================================================================

# Add backend to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ai.depth_pipeline import process_depth_folder


def process_depth_folder_gpu():
    """Process depth folder using GPU"""
    print("\n" + "="*60)
    print("Processing Depth Folder with GPU")
    print("="*60)
    
    # Verify input folder
    if not DEPTH_FOLDER_PATH or not os.path.exists(DEPTH_FOLDER_PATH):
        print(f"❌ Depth folder does not exist: {DEPTH_FOLDER_PATH}")
        return False
    
    # Verify output directory
    if not OUTPUT_DIR:
        print("❌ Output directory not set")
        return False
    
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    
    # Check for depth files
    depth_files = [f for f in os.listdir(DEPTH_FOLDER_PATH) if f.endswith('.gz')]
    if not depth_files:
        print(f"❌ No depth*.gz files found in: {DEPTH_FOLDER_PATH}")
        return False
    
    print(f"Input folder: {DEPTH_FOLDER_PATH}")
    print(f"Output directory: {OUTPUT_DIR}")
    print(f"Found {len(depth_files)} depth files")
    
    # Process folder
    print(f"\nProcessing...")
    import time
    start_time = time.time()
    
    try:
        result = process_depth_folder(
            folder_path=DEPTH_FOLDER_PATH,
            output_dir=OUTPUT_DIR,
            delete_source=False
        )
        
        processing_time = time.time() - start_time
        
        print(f"\n✅ Processing completed in {processing_time:.2f} seconds")
        print(f"   Output file: {result.get('output_data_file')}")
        print(f"   Frames processed: {result.get('frames_analyzed', 0)}")
        
        return True
        
    except Exception as e:
        print(f"❌ Error processing depth folder: {e}")
        import traceback
        traceback.print_exc()
        return False    


def main():
    """Main function"""
    print("\n" + "="*60)
    print("Depth Pipeline GPU Processing")
    print("="*60)
    print(f"Started at: {datetime.now().isoformat()}")
    print(f"Input: {DEPTH_FOLDER_PATH}")
    print(f"Output: {OUTPUT_DIR}")
    print("="*60)
    
    success = process_depth_folder_gpu()
    
    print("\n" + "="*60)
    if success:
        print("✅ Processing completed successfully!")
    else:
        print("❌ Processing failed")
    print("="*60)
    print(f"Completed at: {datetime.now().isoformat()}\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⚠️  Test interrupted by user")
    except Exception as e:
        print(f"\n\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
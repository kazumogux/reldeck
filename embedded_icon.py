#!/usr/bin/env python3
"""
Embedded icon data for RelDeck
"""
import tkinter as tk
import base64
import io

# Embedded GitHub icon (32x32 PNG, base64 encoded)
GITHUB_ICON_B64 = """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"""

def get_icon_photoimage():
    """Get PhotoImage from embedded icon data"""
    try:
        import base64
        import io
        from PIL import Image, ImageTk
        
        # Decode base64 data
        img_data = base64.b64decode(GITHUB_ICON_B64)
        img = Image.open(io.BytesIO(img_data))
        
        # Convert to PhotoImage
        photo = ImageTk.PhotoImage(img)
        return photo
    except ImportError:
        # Fallback if PIL not available - create simple tkinter icon
        return create_simple_tkinter_icon()
    except Exception as e:
        print(f"Warning: Could not load embedded icon: {e}")
        return create_simple_tkinter_icon()

def create_simple_tkinter_icon():
    """Create a simple icon using pure tkinter"""
    try:
        # Return None as fallback - tkinter will use system default
        return None
    except:
        return None

if __name__ == "__main__":
    print("Testing embedded icon...")
    icon = get_icon_photoimage()
    if icon:
        print("✅ Icon loaded successfully")
    else:
        print("⚠️  Using fallback icon")

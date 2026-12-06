import io
import random
from PIL import Image, ImageDraw, ImageFont

def jumble_word(word: str) -> str:
    letters = list(word.upper())
    while True:
        random.shuffle(letters)
        scrambled = "".join(letters)
        if scrambled != word.upper() or len(word) <= 1:
            return scrambled

def create_scramble_banner(card_bytes: bytes, scrambled_word: str) -> io.BytesIO:
    card_img = Image.open(io.BytesIO(card_bytes)).convert("RGBA")
    
    # Scale card proportionally
    card_height = 360
    aspect = card_img.width / card_img.height
    card_width = int(card_height * aspect)
    card_img = card_img.resize((card_width, card_height))

    # Canvas dimensions
    canvas_w = card_width + 480
    canvas_h = card_height + 40
    banner = Image.new("RGBA", (canvas_w, canvas_h), (30, 31, 34, 255))
    draw = ImageDraw.Draw(banner)

    # Draw a matching border behind the card
    border_width = 4
    border_color = (88, 101, 242, 255)  # Discord Blurple
    draw.rectangle(
        [
            20 - border_width, 
            20 - border_width, 
            20 + card_width + border_width - 1, 
            20 + card_height + border_width - 1
        ],
        fill=border_color
    )

    # Paste card on top of the border
    banner.paste(card_img, (20, 20), card_img if card_img.mode == "RGBA" else None)

    # Draw word box on right
    box_x0 = card_width + 40
    box_y0 = 60
    box_x1 = canvas_w - 30
    box_y1 = canvas_h - 60
    
    box_width = box_x1 - box_x0
    box_height = box_y1 - box_y0

    draw.rounded_rectangle(
        [box_x0, box_y0, box_x1, box_y1], 
        radius=15, 
        fill=(43, 45, 49, 255), 
        outline=border_color, 
        width=3
    )

    try:
        font = ImageFont.truetype("arial.ttf", 55)
    except IOError:
        font = ImageFont.load_default()

    # Find the exact center coordinates of the grey box
    center_x = box_x0 + box_width / 2
    center_y = box_y0 + box_height / 2

    # Get exact text bounding box when anchored to the exact middle
    bbox = draw.textbbox((center_x, center_y), scrambled_word, font=font, anchor="mm")

    # Draw black highlight with even padding around the text with curved edges
    pad_x = 20
    pad_y = 15
    draw.rounded_rectangle(
        [bbox[0] - pad_x, bbox[1] - pad_y, bbox[2] + pad_x, bbox[3] + pad_y],
        radius=10, # Adjust this number to make the corners more or less round
        fill=(0, 0, 0, 255)
    )

    # Draw text anchored perfectly in the middle on top of the highlight
    draw.text((center_x, center_y), scrambled_word, fill=(255, 255, 255, 255), font=font, anchor="mm")

    buffer = io.BytesIO()
    banner.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer
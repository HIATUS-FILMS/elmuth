# the conventions on media files shared by the engine and the media database, no database access here

STILL_IMAGE_EXTENSIONS = (".png",)
STILL_DEFAULT_DURATION_MS = 500  # 500ms base duration for still images, stretched via "out"


def length_to_ms(length_text):  # converts the MM:SS or HH:MM:SS length of the database to milliseconds
    seconds = 0
    for part in str(length_text).split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000
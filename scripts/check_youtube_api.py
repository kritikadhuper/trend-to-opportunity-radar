import os
from dotenv import load_dotenv
import requests

load_dotenv()

api_key = os.getenv("YOUTUBE_API_KEY")

if not api_key:
    print("API key not found in .env")
else:
    url = "https://www.googleapis.com/youtube/v3/videos"
    params = {
        "part": "snippet",
        "chart": "mostPopular",
        "regionCode": "IN",
        "maxResults": 1,
        "key": api_key,
    }

    response = requests.get(url, params=params, timeout=20)

    if response.status_code == 200:
        print("YouTube API key works!")
    else:
        print("API test failed:", response.status_code)
        print(response.json().get("error", {}).get("message", "Unknown error"))
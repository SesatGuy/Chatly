# Chatly
A Light Messaging Website powered by Python
A messaging website for everyone. It's trying to offer a Privacy, Lightweight and anonymous for a basic public chat that everyone can use easily. It's built using HTML, CSS, Javascript and Python. It's indeed still a new website and may buggy.

***NOTE: Because this website is still new and using a free hosting for the public testing, there's may a bugs everywhere and will not work as expected!***

## Features
- You post messages or image with caption.
- There's a avatar setting so you can put display name, description and profile image.
- Image is heavily optimized to keep server storage low.
- The message can include a reply or a mention to trigger a notification
- It can create a public/private chatroom with basic permission for owner and moderators.
- Private chatroom is secured with a Room ID and Access key to join it.

## Incoming features
- Better website synchronization so it can be a proper livechat
- Expand admin power in public/private chatroom
- Fixed bugs on current features
- No idea (Give me idea)

## Preview

<img width="1073" height="740" alt="image" src="https://github.com/user-attachments/assets/d58f1666-59c0-4784-9697-32d81af922c3" />

## How to setup on your own 

1. Download it and unzip
```
cd ~/Chatly
```
2. Set the server option in `config.py` for database and owner account stuffs. (Image processing limits and quality are in `server/common.py`.)
3. Setup Virtual Environment and Turn it on 
```
python3 -m venv .venv
source .venv/bin/activate
```
4. Install Dependencies
```
pip install -r requirements.txt
```
4. Start It
```
python app.py
```

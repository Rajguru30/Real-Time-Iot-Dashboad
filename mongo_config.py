from pymongo import MongoClient
import os

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/")
DB_NAME = os.getenv("DB_NAME", "thingspeak_clone")

def get_db():
    client = MongoClient(MONGO_URI)
    return client[DB_NAME]

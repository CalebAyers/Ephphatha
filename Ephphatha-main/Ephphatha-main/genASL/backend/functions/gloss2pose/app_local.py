import os
import re
import subprocess
from threading import Thread
import boto3
from boto3.dynamodb.conditions import Key
import uuid
import pathlib
import configparser
import logging

# Setup basic logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# These will be loaded from config but can be overridden by environment variables
POSE_BUCKET = os.environ.get("POSE_BUCKET", "gen-asl-test")
ASL_DATA_BUCKET = os.environ.get("ASL_DATA_BUCKET", "gen-asl-uploads")
KEY_PREFIX = os.environ.get("KEY_PREFIX", "data/gloss2pose/lookup/")
TABLE_NAME = os.environ.get("TABLE_NAME", 'gen-asl-gloss-test1')
FFMPEG_PATH = os.environ.get("FFMPEG_PATH", "ffmpeg")


def lambda_handler(event, context):
    """
    This function takes gloss sentence as input and split them by spaces to individual gloss
    and query DynamoDB to get the items matching gloss and returns a list of temporary signed URls as output
    Parameters
    ----------
    event: dict, required
        Input event to the Lambda function

    context: object, required
        Lambda Context runtime methods and attributes

    Returns
    ------
        dict: Object containing details of the stock selling transaction
    """
    # Get the Gloss from event, with a default for local testing
    gloss_sentence = event.get("Gloss", "HELLO WORLD")
    pose_only = event.get("PoseOnly", False)

    logging.info(f"Processing gloss sentence: '{gloss_sentence}'")
    return gloss_to_video(gloss_sentence, pose_only=pose_only)


def get_sign_ids_for_gloss(gloss_sentence, table):
    """Queries DynamoDB to get sign IDs for a sentence of gloss terms."""
    sign_ids = []
    for gloss in gloss_sentence.split(" "):
        gloss = re.sub('[,!?.]', '', gloss.strip().upper())
        if not gloss:
            continue

        try:
            response = table.query(KeyConditionExpression=Key('Gloss').eq(gloss))
            if response.get('Count', 0) > 0:
                # For now, pick the first item in the response
                sign_ids.append(response['Items'][0]['SignID'])
            else:
                # If no sign is found, finger-spell it
                logging.warning(f"Gloss '{gloss}' not found. Attempting to finger-spell.")
                for char in gloss:
                    char_response = table.query(KeyConditionExpression=Key('Gloss').eq(char))
                    if char_response.get('Count', 0) > 0:
                        sign_ids.append(char_response['Items'][0]['SignID'])
                    else:
                        logging.error(f"Finger-spelling character '{char}' not found in DynamoDB.")
        except Exception as e:
            logging.error(f"Error querying DynamoDB for gloss '{gloss}': {e}")

    return sign_ids

def gloss_to_video(gloss_sentence, pose_only=False, pre_sign=True):
    """
    Converts a gloss sentence to one or two videos (pose and sign).
    """
    uniq_key = str(uuid.uuid4())
    dynamodb = boto3.resource('dynamodb')
    table = dynamodb.Table(TABLE_NAME)

    sign_ids = get_sign_ids_for_gloss(gloss_sentence, table)

    if not sign_ids:
        logging.error("No sign IDs found for the given gloss sentence. Cannot generate video.")
        return {"error": "Could not generate video for the given gloss."}

    logging.info(f"Found sign IDs: {sign_ids}")

    return_dict = {}
    threads = []

    pose_thread = Thread(target=process_videos, args=(return_dict, "pose", sign_ids, uniq_key, pre_sign))
    threads.append(pose_thread)
    pose_thread.start()

    if not pose_only:
        sign_thread = Thread(target=process_videos, args=(return_dict, "sign", sign_ids, uniq_key, pre_sign))
        threads.append(sign_thread)
        sign_thread.start()

    for t in threads:
        t.join()

    response = {'PoseURL': return_dict.get("pose")}
    if not pose_only:
        response['SignURL'] = return_dict.get("sign")

    return response


def process_videos(return_dict, video_type, sign_ids, uniq_key, pre_sign):
    """Downloads, concatenates, and uploads videos for a given type (pose or sign)."""
    boto3.setup_default_session(profile_name='default')
    s3 = boto3.client('s3')

    temp_folder = f"/tmp/{uniq_key}/"
    video_folder = pathlib.Path(temp_folder) / video_type
    video_folder.mkdir(parents=True, exist_ok=True)

    concat_file_path = pathlib.Path(temp_folder) / f"{video_type}.txt"
    output_video_path = pathlib.Path(temp_folder) / f"{video_type}.mp4"

    with open(concat_file_path, 'w') as writer:
        for sign_id in sign_ids:
            key = f"{KEY_PREFIX}{video_type}/sign-{sign_id}.mp4" if video_type == "sign" else f"{KEY_PREFIX}{video_type}/pose-{sign_id}.mp4"
            local_file_name = video_folder / f"{video_type}-{sign_id}.mp4"
            try:
                s3.download_file(POSE_BUCKET, key, str(local_file_name))
                writer.write(f"file '{local_file_name.resolve()}'\n")
            except Exception as e:
                logging.error(f"Failed to download s3://{POSE_BUCKET}/{key}: {e}")
                continue

    # Combine the videos using ffmpeg
    # Using a CPU-based command to avoid hardware resource conflicts with the real-time audio ffmpeg process.
    # The '-c copy' flag tells ffmpeg to stream-copy the video data without re-encoding, which is very fast.
    cmd = f"{FFMPEG_PATH} -f concat -safe 0 -i {concat_file_path} -c copy {output_video_path}"
    logging.info(f"Running ffmpeg command: {cmd}")
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=True, check=True)
    except subprocess.CalledProcessError as e:
        logging.error(f"ffmpeg failed for {video_type}: {e.stderr.decode()}")
        return_dict[video_type] = None
        return

    if pre_sign:
        s3_upload_key = f"{uniq_key}/{video_type}.mp4"
        s3.upload_file(str(output_video_path), ASL_DATA_BUCKET, s3_upload_key)
        video_url = s3.generate_presigned_url(
            ClientMethod='get_object',
            Params={'Bucket': ASL_DATA_BUCKET, 'Key': s3_upload_key},
            ExpiresIn=604800
        )
        return_dict[video_type] = video_url
    else:
        return_dict[video_type] = str(output_video_path)

if __name__ == "__main__":
    config_parser = configparser.ConfigParser()
    # Construct path relative to this script's location to make it robust
    config_path = pathlib.Path("../../../config.ini")

    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found at {config_path}")

    config_parser.read(config_path)
    config = config_parser['DEFAULT']
    print(config.get('region'))


    TABLE_NAME = config.get("table_name", TABLE_NAME)
    KEY_PREFIX = f'{config.get("s3_prefix", "data")}/gloss2pose/lookup/'

    result = lambda_handler({"Gloss": "AND WHAT YOU SEE IN DAVID SOMEONE WHO KNOWS YOUR WAY", "PoseOnly": False}, {})
    logging.info(f"Final URLs: {result}")
import collections
import numpy as np
import os
import re
import webrtcvad
import queue
import time
import threading
import asyncio
import ffmpeg
import json
import logging
import sys
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn
import requests

from faster_whisper import WhisperModel
from speech_to_asl_gloss import english_to_asl_gloss, load_gloss_set, load_gloss_map
import GPUtil

# Suppress INFO logs from faster_whisper to clean up console output
logging.getLogger("faster_whisper").setLevel(logging.WARNING)

# Add the path to the GenASL gloss2pose function and import it
sys.path.append(r"c:\Users\duoen\Desktop\Code\GenASL\genai-asl-avatar-generator\backend\functions\gloss2pose")
from app_local import gloss_to_video

# --- Configuration ---
MODEL_SIZE = "tiny.en"
SAMPLE_RATE = 16000
FRAME_DURATION_MS = 30
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_DURATION_MS / 1000)
MIN_BUFFER_DURATION_S = 4 # 5  # Minimum audio buffer size in seconds before transcribing
TRANSCRIPTION_INTERVAL_S = 0.1 # How often to check if we should transcribe
VAD_AGGRESSIVENESS = 3

class TextRefiner:
    """
    A class to refine transcribed text using a lightweight FLAN-T5 model.
    It corrects grammar, punctuation, and minor transcription errors.
    """ 

    def refine(self, text: str) -> str:
        """Corrects and refines a given text string."""
        if not text.strip():
            return ""
        
        # This model is instruction-tuned. We provide a clear prompt.
        prompt = f"Correct the following text for grammar and transcription errors: {text}"
        input_ids = self.tokenizer(prompt, return_tensors="pt").input_ids

        print("Refining text...")
        # Use greedy decoding (no num_beams) and a shorter max_length for much faster CPU performance.
        # Beam search is too slow for real-time use on a CPU.
        outputs = self.model.generate(input_ids, max_length=128)
        print("Text refined.")

        return self.tokenizer.decode(outputs[0], skip_special_tokens=True)

class RealTimeWhisperSlidingWindow:
    def __init__(self, model_size, gloss_csv="", gloss_map_csv=""):
        print("\nLoading Whisper model...")
        
        # Auto-detect device and compute type for robustness
        #print(GPUtil.getGPUs())
        use_gpu = False
        try:
            if GPUtil.getGPUs():
                use_gpu = True
            else:
                use_gpu = False
        except ImportError:
            print("GPUtil not found, defaulting to CPU.")
            use_gpu = False

        if use_gpu:
            device = "cuda"
            compute_type = "float16" # Recommended for GPU
        else:
            device = "cpu"
            compute_type = "int8" # Recommended for CPU

        print(f"Initializing WhisperModel on device: '{device}' with compute_type: '{compute_type}'")
        self.model = WhisperModel(model_size, device='cpu', compute_type='int8')
        self.vad = webrtcvad.Vad(VAD_AGGRESSIVENESS)

        self.audio_buffer = collections.deque()
        self.prompt_context = "" # Stores the full transcript to provide context
        self.stop_event = threading.Event()
        self.transcription_queue = queue.Queue()
        self.video_queue = queue.Queue()
        self.producer_thread = None
        self.consumer_thread = None
        self.video_worker_thread = None
        self.static_prompt = ""
        self.main_loop = None  # Will be set when the server starts
        self.processed_text = "" # The full English text after sentence processing
        self.processed_gloss_sentences = set() # A set to track which gloss sentences have been sent for video generation
        self.refiner = TextRefiner()

        print("\nLoading ASL gloss resources...")
        self.gloss_library = load_gloss_set(gloss_csv) if gloss_csv else set()
        self.en2gloss_map = load_gloss_map(gloss_map_csv) if gloss_map_csv else {}
        print("ASL gloss resources loaded.")

    def _find_last_speech_index(self, audio_deque):
        """
        Scans the audio buffer from the end to find the last frame of speech.
        This helps in segmenting audio at natural pauses.
        Returns the index of the last frame of speech.
        """
        if not audio_deque:
            return -1

        # We need a small number of consecutive silent frames to confirm a pause.
        # 5 frames = 150ms of silence.
        REQUIRED_SILENT_FRAMES = 1

        # Create a copy of the deque as a list to prevent mutation during iteration
        audio_list = list(audio_deque)
        num_frames = len(audio_list)
        consecutive_silent_frames = 0

        # Iterate backwards over the copied list
        for j, frame in enumerate(reversed(audio_list)):
            i = num_frames - 1 - j # Calculate original index

            # VAD expects 16-bit PCM audio
            audio_int16 = (frame * 32767).astype(np.int16)
            audio_bytes = audio_int16.tobytes()

            if not self.vad.is_speech(audio_bytes, SAMPLE_RATE):
                consecutive_silent_frames += 1
            else:
                # We found speech. If we already passed a block of silence, we're done.
                if consecutive_silent_frames >= REQUIRED_SILENT_FRAMES:
                    return i # Return the index of the last speech frame found
                consecutive_silent_frames = 0 # Reset if speech is found
        
        return num_frames - 1

    def process_transcription(self):
        """Continuously processes the audio buffer for transcription."""
        while not self.stop_event.is_set():
            time.sleep(TRANSCRIPTION_INTERVAL_S)

            if not self.audio_buffer:
                continue

            current_duration_s = len(self.audio_buffer) * FRAME_SAMPLES / SAMPLE_RATE
            if current_duration_s < MIN_BUFFER_DURATION_S:
                continue

            last_speech_frame_index = self._find_last_speech_index(self.audio_buffer)

            if last_speech_frame_index == -1: # No speech found in the recent buffer
                break
            
            # We'll transcribe up to and including the last speech frame
            frames_to_transcribe_count = last_speech_frame_index + 1
            
            # Create the audio chunk for transcription
            audio_chunk_list = [self.audio_buffer.popleft() for _ in range(frames_to_transcribe_count)]
            
            if audio_chunk_list:
                self.transcription_queue.put(audio_chunk_list)

    def transcribe_chunk(self, audio_data, websocket: WebSocket):
        """Transcribes a chunk of audio and manages the buffer."""
        try:
            full_audio = np.concatenate(audio_data).flatten().astype(np.float32)

            # Use the last part of the transcript as a prompt for better context
            prompt = self.static_prompt + " " + self.prompt_context

            #print("\nTranscribing new audio chunk...")
            segments, _ = self.model.transcribe(
                full_audio,
                language="en",
                beam_size=5,
                initial_prompt=prompt,
                vad_filter=True,
            )

            new_text = "".join(segment.text for segment in segments)

            # "Trust the Model" approach:
            # If the new text starts with the prompt (or a significant part of it)
            # and is longer, we accept it as the new ground truth.
            # This is more robust than trying to append small fragments.
            new_text_trimmed = new_text.strip()
            if not new_text_trimmed:
                return
            
            # Append the new text to the prompt_context, avoiding simple duplication.
            # The `initial_prompt` to Whisper handles most of the overlap.
            if not self.prompt_context.endswith(new_text_trimmed):
                 self.prompt_context = (self.prompt_context + ' ' + new_text_trimmed).strip()

            # --- Optimized Refinement Logic ---
            # Refine only the last part of the text to be more efficient.
            # if self.prompt_context:
            #     words = self.prompt_context.split()
            #     if len(words) > 20:
            #         # Separate the stable part from the part to be refined
            #         context_prefix = " ".join(words[:-20])
            #         text_to_refine = " ".join(words[-20:])
            #         self.prompt_context = context_prefix + " " + self.refiner.refine(text_to_refine)
            #     else:
            #         self.prompt_context = self.refiner.refine(self.prompt_context)

            self.prompt_context = self.prompt_context.strip()

            # Parse self.prompt_context into sentences based on "." or "..."
            # This regex splits the string by periods or ellipses, keeping the delimiters.
            # Split by punctuation, keeping the delimiter. This avoids variable-width lookbehind issues.
            parts = re.split(r'([?!]|\.{1,3})', self.prompt_context)
            sentences = []
            # Reassemble sentences by joining text parts with their delimiters.
            for i in range(0, len(parts) - 1, 2):
                sentences.append((parts[i] + parts[i+1]).strip())
            if len(parts) % 2 == 1 and parts[-1].strip(): # Add any trailing text
                sentences.append(parts[-1].strip())

            # Ensure each sentence ends with a period and concatenate them
            processed_sentences = []
            num_sentences = len(sentences)
            for i, sentence in enumerate(sentences):
                current_sentence = sentence

                if sentence.endswith(('.', '...', '-')):
                    # Check if there is a next sentence and if it starts with a lowercase letter.
                    if i + 1 < num_sentences:
                        next_sentence = sentences[i + 1]
                        current_sentence = sentence.rstrip('.-')
                        if next_sentence and next_sentence[0].isupper():
                            current_sentence += '.'
                    else: # It's the last sentence, so add a period if it's missing.
                        current_sentence = sentence.rstrip('.-')
                elif not sentence.endswith(('.', '!', '?')):
                    # Check if there is a next sentence and if it starts with a lowercase letter.
                    if i + 1 < num_sentences:
                        next_sentence = sentences[i + 1]
                        if next_sentence and next_sentence[0].isupper():
                            current_sentence += '.'
                    else: # It's the last sentence, so add a period if it's missing.
                        current_sentence += '.'

                processed_sentences.append(current_sentence)
            self.processed_text = " ".join(processed_sentences)

            # Convert the processed English text to ASL Gloss
            asl_gloss = ""
            if self.processed_text:
                asl_gloss = english_to_asl_gloss(
                    self.processed_text,
                    library=self.gloss_library,
                    en2gloss=self.en2gloss_map)

            # --- Video Generation Logic ---
            # Compare with the last processed gloss to find new sentences
            if asl_gloss:
                # Split the entire gloss string into potential sentences
                all_sentences = [s.strip() for s in asl_gloss.split('/')]
                
                # The last part is incomplete until a '/' follows it.
                # We process all parts except the last one.
                complete_sentences = all_sentences[:-1]
                
                for sentence in complete_sentences:
                    # Strip punctuation and ensure it's not a sentence we've already processed
                    cleaned_sentence = re.sub(r'[^\w\s-]', '', sentence).strip()
                    if cleaned_sentence and cleaned_sentence not in self.processed_gloss_sentences:
                        self.video_queue.put((cleaned_sentence, websocket))
                        # Add the newly queued sentence to our set of processed sentences
                        self.processed_gloss_sentences.add(cleaned_sentence)
                
            # os.system('cls' if os.name == 'nt' else 'clear')
            # print(f"--> {self.processed_text}\n\nGLOSS: {asl_gloss}\n", flush=True)


        except Exception as e:
            print(f"Transcription error: {e}")

    def transcription_worker(self):
        """The dedicated worker thread that processes transcriptions sequentially."""
        while not self.stop_event.is_set():
            try:
                # Wait for an item to appear in the queue
                # We need the websocket object here to pass it down
                audio_data, websocket = self.transcription_queue.get(timeout=1)
                self.transcribe_chunk(audio_data, websocket)
                self.transcription_queue.task_done()
            except queue.Empty:
                continue

    def video_generation_worker(self):
        """The dedicated worker thread that processes gloss sentences to generate videos."""
        while not self.stop_event.is_set():
            try:
                gloss_sentence, websocket = self.video_queue.get(timeout=1)
                if gloss_sentence:
                    print(f"\nGenerating video for gloss: '{gloss_sentence}'")

                    glossToVideoApi = "https://rc0agxi1lk.execute-api.us-west-1.amazonaws.com/default/gloss-to-video-function"
                    headers = {
                        "Content-Type": "application/json"
                    }
                    payload = { 
                        "Gloss": gloss_sentence,
                        "SignOnly": True 
                    }

                    response = requests.post(glossToVideoApi, headers=headers, json=payload)

                    if response.status_code == 200:
                        video_urls = response.json()
                    else:
                        print(f"Error from gloss-to-video API: {response.status_code} - {response.text}")
                        video_urls = None

                    # --- Refined URL Handling and Sending ---
                    # Check for the primary key 'SignURL', with a fallback to 'sign' for compatibility.
                    sign_url = None
                    if video_urls:
                        sign_url = video_urls.get("SignURL") or video_urls.get("sign")

                    if sign_url:
                        print(f"Video generated, sending URL to client: {sign_url}")
                        message = json.dumps({"avatarUrl": sign_url})
                        # Schedule the send operation on the main event loop
                        asyncio.run_coroutine_threadsafe(websocket.send_text(message), self.main_loop)
                    else:
                        print(f"Video generation succeeded, but no 'SignURL' or 'sign' key found in response: {video_urls}")

            except queue.Empty:
                continue

    async def _read_stream(self, stream):
        """Helper to read from ffmpeg's stdout and push to the audio buffer."""
        while True:
            expected_bytes = FRAME_SAMPLES * 4  # 4 bytes for float32
            in_bytes = await stream.read(expected_bytes)
            if not in_bytes:
                break
            # Only process and append if we have a full frame of audio
            if len(in_bytes) == expected_bytes:
                audio_np = np.frombuffer(in_bytes, dtype=np.float32)
                self.audio_buffer.append(audio_np)

    async def _write_stream(self, stream, websocket: WebSocket):
        """Helper to read from the websocket and write to ffmpeg's stdin."""
        try:
            while True:
                audio_chunk = await websocket.receive_bytes()
                if audio_chunk:
                    stream.write(audio_chunk)
                    await stream.drain()
        except WebSocketDisconnect:
            # Client disconnected, we can stop writing.
            pass

    async def process_websocket_stream(self, websocket: WebSocket):
        """Receives audio from WebSocket, decodes it, and puts it in the buffer."""
        #print("WebSocket client connected.")

        # Override the transcription queue to pass the websocket object
        original_put = self.transcription_queue.put
        self.transcription_queue.put = lambda item: original_put((item, websocket))

        total_bytes_received = 0
        try:
            # Use asyncio's subprocess to prevent blocking the event loop
            ffmpeg_command = [
                'ffmpeg',
                '-f', 'webm',
                '-i', 'pipe:0',
                '-f', 'f32le',
                '-ar', str(SAMPLE_RATE),
                '-ac', '1',
                'pipe:1'
            ]
            process = await asyncio.create_subprocess_exec(
                *ffmpeg_command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )

            # Create two concurrent tasks for reading and writing
            read_task = asyncio.create_task(self._read_stream(process.stdout))
            write_task = asyncio.create_task(self._write_stream(process.stdin, websocket))

            # Wait for both tasks to complete.
            # The write_task will finish when the websocket disconnects.
            # The read_task will finish when ffmpeg's stdout is closed.
            await asyncio.gather(read_task, write_task)

            await process.wait()

        except WebSocketDisconnect:
            print("WebSocket client disconnected.")
        except Exception as e:
            print(f"Error in WebSocket processing: {e}")
        finally:
            if 'process' in locals() and process.returncode is None:
                try:
                    process.kill()
                    await process.wait()
                    print("Cleaned up ffmpeg process.")
                except ProcessLookupError:
                    pass # process already terminated
            # Restore original queue put method
            self.transcription_queue.put = original_put

    def start_server(self, host="127.0.0.1", port=8000):
        """Starts the FastAPI server and transcription threads."""
        app = FastAPI()

        @app.on_event("startup")
        async def startup_event():
            """Starts the background threads when the server starts."""
            self.main_loop = asyncio.get_running_loop()
            self.producer_thread = threading.Thread(target=self.process_transcription)
            self.consumer_thread = threading.Thread(target=self.transcription_worker)
            self.video_worker_thread = threading.Thread(target=self.video_generation_worker)
            
            self.producer_thread.start()
            self.consumer_thread.start()
            self.video_worker_thread.start()
            print("Background threads started.")

        @app.on_event("shutdown")
        def shutdown_event():
            """Stops the background threads when the server shuts down."""
            print("\nServer shutting down. Stopping threads...")
            self.stop_event.set()
            self.producer_thread.join()
            self.consumer_thread.join()
            self.video_worker_thread.join()
            print("All threads finished. Exiting.")

        @app.websocket("/ws/stream")
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()
            await self.process_websocket_stream(websocket)

        print(f"\nStarting server at ws://{host}:{port}/ws/stream. Press Ctrl+C to stop.")
        uvicorn.run(app, host=host, port=port)

if __name__ == "__main__":
    os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

    transcriber = RealTimeWhisperSlidingWindow(
        MODEL_SIZE, gloss_csv="", gloss_map_csv="")
    transcriber.start_server()

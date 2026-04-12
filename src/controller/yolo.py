import os
import time
from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QImage
import cv2
from ultralytics import YOLO
import pyrealsense2 as rs
import numpy as np

from configs.config_manager import ConfigManager
from controller.serial import SerialController
from services.database import insert_detection
from utils.path import ROOT_DIR


class YOLOThreadController(QThread):
    frame_ready = pyqtSignal(QImage)
    detection_ready = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.running = False

        # RealSense pipeline will be initialized here
        self.pipeline = rs.pipeline()
        config = rs.config()
        # color + depth 640x480 @30
        config.enable_stream(rs.stream.color, 640, 480, rs.format.bgr8, 30)
        config.enable_stream(rs.stream.depth, 640, 480, rs.format.z16, 30)

        # start pipeline now (safe to start here)
        self.profile = self.pipeline.start(config)
        # get depth scale (meters per unit)
        self.depth_scale = self.profile.get_device().first_depth_sensor().get_depth_scale()
        print(f"[YOLOThread] Depth scale: {self.depth_scale} m per unit")
        # align depth -> color
        self.align = rs.align(rs.stream.color)

        # configuration + model + serial
        self._init_configs()
        self._init_serial_controller()

    # ---------------------
    # Initialization
    # ---------------------
    def _init_configs(self):
        self.config_manager = ConfigManager()
        self.configs = self.config_manager.get_all()

        # kept for backward compatibility though we use RealSense
        self.camera_index = self.configs.get("CAMERA_INDEX", 0)
        self.model_name = self.configs.get("YOLO_MODEL", "yolo11n_ncnn_model")
        self.conf_threshold = float(self.configs.get("CONFIDENCE", 0.6))
        self.serial_port = self.configs.get("SERIAL_PORT", "")
        self.baudrate = int(self.configs.get("BAUDRATE", 9600))
        self.frame_skip = int(self.configs.get("FPS", 5))  # how many frames to skip between inference
        # lidar_threshold was in cm previously — convert to meters for compatibility
        self.lidar_threshold_cm = float(self.configs.get("LIDAR_THRESHOLD", 200))
        self.max_distance_m = self.lidar_threshold_cm / 100.0  # meters

        # min/max distance to consider valid (meters)
        # Default minimal 0.1 m (10 cm)
        self.min_distance_m = float(self.configs.get("MIN_DISTANCE_M", 0.10))

        self.counter = 0

        # load model
        self.model = YOLO(self._get_model_path(self.model_name))

    def _get_model_path(self, model_name):
        # model folder under ROOT_DIR/models/<model_name>
        MODEL_PATH = os.path.join(ROOT_DIR, "models", model_name)
        print(f"[YOLOThread] Model path: {MODEL_PATH}")
        return MODEL_PATH

    def _init_serial_controller(self):
        if self.serial_port:
            self.serial_controller = SerialController(
                port=self.serial_port, baudrate=self.baudrate
            )
            self.serial_controller.start()
        else:
            self.serial_controller = None

    # ---------------------
    # Helper utilities
    # ---------------------
    def _is_distance_valid(self, distance_m):
        """Return True if distance (m) is within configured valid range."""
        if distance_m is None:
            return False
        if distance_m <= 0:
            return False
        if distance_m < self.min_distance_m:
            return False
        if distance_m > self.max_distance_m:
            return False
        return True

    def get_object_position(self, frame_width, box):
        """Return 'LEFT' or 'RIGHT' based on bounding box center."""
        coords = box.xyxy[0]
        # handle both tensor or numpy array
        if hasattr(coords, "cpu"):
            coords = coords.cpu().numpy()
        x1, y1, x2, y2 = coords
        x_center = (x1 + x2) / 2
        half_width = frame_width / 2
        return "LEFT" if x_center < half_width else "RIGHT"

    def _send_serial_message(self, message):
        """Send LEFT/RIGHT to Arduino through SerialController."""
        if (
            self.serial_controller
            and hasattr(self.serial_controller, "ser")
            and self.serial_controller.ser
            and getattr(self.serial_controller.ser, "is_open", False)
        ):
            if self.serial_controller.is_busy:
                print("[YOLOThread] Arduino is BUSY → Skip sending")
                self.detection_ready.emit("[YOLOThread] Arduino is BUSY → Skip sending")
                return
            # send message (SerialController._encode_command handles LEFT/RIGHT->L/R)
            try:
                self.serial_controller.send(message)
                print(f"[YOLOThread] Sent serial message: {message}")
            except Exception as e:
                print(f"[YOLOThread] Serial send failed: {e}")
                self.detection_ready.emit(f"[ERROR] Serial send failed: {e}")

    # keep setup() for compatibility with inference.py (no-op for RealSense)
    def setup(self):
        # For backward compatibility inference.py calls setup() before start()
        # RealSense already started in __init__, so we simply return
        return

    # ---------------------
    # Main loop
    # ---------------------
    def run(self):
        self.running = True
        last_annotated = None

        try:
            while self.running:
                # Read frames from RealSense
                try:
                    frames = self.pipeline.wait_for_frames(timeout_ms=5000)
                except Exception as e:
                    # sometimes wait_for_frames times out or fails; log and continue
                    self.detection_ready.emit(f"[ERROR] RealSense frame error: {e}")
                    continue

                aligned = self.align.process(frames)
                color_frame = aligned.get_color_frame()
                depth_frame = aligned.get_depth_frame()

                if not color_frame or not depth_frame:
                    # no valid frame
                    QThread.msleep(5)
                    continue

                color_image = np.asanyarray(color_frame.get_data())
                depth_image = np.asanyarray(depth_frame.get_data())

                h, w = color_image.shape[:2]
                frame_center = w // 2

                # control inference frequency
                self.counter += 1
                do_detect = (self.counter % max(1, self.frame_skip)) == 0

                annotated = color_image.copy()  # fallback if no detection
                closest_left = None   # (box, distance_m, label, conf)
                closest_right = None  # (box, distance_m, label, conf)

                if do_detect:
                    # run YOLO on color_image
                    results = self.model(
                        color_image,
                        imgsz=640,
                        verbose=False,
                        conf=self.conf_threshold,
                    )

                    # annotated image from result (plot draws all detections)
                    try:
                        annotated = results[0].plot() if len(results) > 0 else color_image.copy()
                    except Exception:
                        annotated = color_image.copy()

                    # iterate detections and compute depth per bbox center
                    if results and results[0].boxes is not None and len(results[0].boxes) > 0:
                        for box in results[0].boxes:
                            # get bbox coords robustly (tensor or numpy)
                            coords = box.xyxy[0]
                            if hasattr(coords, "cpu"):
                                coords = coords.cpu().numpy()
                            x1, y1, x2, y2 = [int(v) for v in coords]

                            # center point, clipped to image
                            cx = int((x1 + x2) / 2)
                            cy = int((y1 + y2) / 2)
                            cx = np.clip(cx, 0, w - 1)
                            cy = np.clip(cy, 0, h - 1)

                            # read depth and convert to meters
                            try:
                                depth_raw = int(depth_image[cy, cx])
                                distance_m = float(depth_raw) * float(self.depth_scale)
                            except Exception:
                                distance_m = None

                            # label & conf
                            # box.cls and box.conf might be tensor -> convert safely
                            try:
                                cls_val = box.cls[0]
                                if hasattr(cls_val, "cpu"):
                                    cls_id = int(cls_val.cpu().numpy())
                                else:
                                    cls_id = int(cls_val)
                            except Exception:
                                cls_id = 0
                            label = results[0].names[cls_id] if results else "obj"

                            try:
                                conf_val = box.conf[0]
                                if hasattr(conf_val, "cpu"):
                                    conf = float(conf_val.cpu().numpy())
                                else:
                                    conf = float(conf_val)
                            except Exception:
                                conf = 0.0

                            # determine position
                            position = "LEFT" if cx < frame_center else "RIGHT"
                            
                            distance_text = (
                                f"{distance_m:.2f} m" if (distance_m and distance_m > 0) else "N/A"
                            )

                            # emit detection log for UI (all objects)
                            # keep consistent format with previous implementation (cm)
                            dist_cm = int(distance_m * 100) if (distance_m and distance_m > 0) else -1
                            self.detection_ready.emit(
                                f"{position} |{label}| {conf:.2f}| {dist_cm if dist_cm>=0 else 'N/A'} cm"
                            )

                            # update closest per side (only if distance valid)
                            if distance_m and self._is_distance_valid(distance_m):
                                if position == "LEFT":
                                    if closest_left is None or distance_m < closest_left[1]:
                                        closest_left = (position, distance_m, label, conf)
                                else:  # RIGHT
                                    if closest_right is None or distance_m < closest_right[1]:
                                        closest_right = (position, distance_m, label, conf)
                
                
                            label_text = f"{position} | {label} | {conf:.2f} | {distance_text}"
                            cv2.putText(
                                annotated,
                                label_text,
                                (x1, max(y1 - 10, 0)),
                                cv2.FONT_HERSHEY_SIMPLEX,
                                0.6,
                                (0, 255, 0),
                                2,
                                cv2.LINE_AA
                            )
                            
                else:
                    # reuse last annotated frame if skipping detection
                
                    annotated = last_annotated if last_annotated is not None else color_image.copy()

                # Send serial only for closest valid objects (LEFT and RIGHT)
                # Simpan ke MySQL setiap deteksi yang dikirim ke serial (confidence, posisi, timestamp)
                try:
                    if closest_left:
                        position, _dist, _label, conf = closest_left
                        self._send_serial_message("LEFT")
                        insert_detection(confidence=conf, position=position)
                    if closest_right:
                        position, _dist, _label, conf = closest_right
                        self._send_serial_message("RIGHT")
                        insert_detection(confidence=conf, position=position)
                except Exception as e:
                    # log serial send error
                    self.detection_ready.emit(f"[ERROR] Serial send error: {e}")

                # Prepare image for Qt (convert to RGB)
                try:
                    rgb = cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB)
                    h2, w2 = rgb.shape[:2]
                    bytes_per_line = 3 * w2
                    qt_image = QImage(rgb.data, w2, h2, bytes_per_line, QImage.Format_RGB888).copy()
                    # emit frame to UI
                    self.frame_ready.emit(qt_image)
                except Exception as e:
                    # fallback: convert original color_image
                    try:
                        rgb = cv2.cvtColor(color_image, cv2.COLOR_BGR2RGB)
                        h2, w2 = rgb.shape[:2]
                        qt_image = QImage(rgb.data, w2, h2, 3 * w2, QImage.Format_RGB888).copy()
                        self.frame_ready.emit(qt_image)
                    except Exception as e2:
                        self.detection_ready.emit(f"[ERROR] Image conversion error: {e2}")

                # keep last_annotated for frame-skip behavior
                last_annotated = annotated

                # small sleep to yield
                QThread.msleep(1)

        except Exception as e:
            self.detection_ready.emit(f"[ERROR] YOLOThread run error: {e}")

        # ensure pipeline stopped
        try:
            self.pipeline.stop()
        except Exception:
            pass

    # ---------------------
    # stop & cleanup
    # ---------------------
    def stop(self):
        print("[YOLOThread] Stop requested")
        self.running = False

        # wait for thread to finish
        if self.isRunning():
            self.wait()

        # stop real sense pipeline
        try:
            self.pipeline.stop()
        except Exception:
            pass

        # cleanup serial controller
        if getattr(self, "serial_controller", None):
            try:
                self.serial_controller.stop()
            except Exception:
                pass
            self.serial_controller = None

        print("[YOLOThread] Fully stopped")

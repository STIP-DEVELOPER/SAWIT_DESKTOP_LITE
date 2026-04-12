import sys
import pyrealsense2 as rs
import numpy as np
import cv2
from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QImage, QPixmap
from PyQt5.QtWidgets import QApplication, QWidget, QLabel, QVBoxLayout, QTextEdit
from ultralytics import YOLO


class DepthCameraYOLO(QThread):
    frame_ready = pyqtSignal(QImage)
    log_signal = pyqtSignal(str)

    def __init__(self, model_path="models/yolo11n_ncnn_model"):
        super().__init__()
        self.running = True

        # Load YOLO11n NCNN model
        self.model = YOLO(model_path)
        self.log(f"YOLO model loaded from {model_path}")

        # Initialize RealSense
        self.pipeline = rs.pipeline()
        config = rs.config()
        config.enable_stream(rs.stream.color, 640, 480, rs.format.bgr8, 30)
        config.enable_stream(rs.stream.depth, 640, 480, rs.format.z16, 30)

        self.profile = self.pipeline.start(config)
        self.depth_scale = self.profile.get_device().first_depth_sensor().get_depth_scale()
        self.log(f"Depth scale: {self.depth_scale} m per unit")

        # Align depth → color
        self.align = rs.align(rs.stream.color)

    def log(self, text: str):
        print(text)
        self.log_signal.emit(text)

    def run(self):
        while self.running:
            try:
                frames = self.pipeline.wait_for_frames()
                aligned_frames = self.align.process(frames)

                color_frame = aligned_frames.get_color_frame()
                depth_frame = aligned_frames.get_depth_frame()

                if not color_frame or not depth_frame:
                    continue

                color_image = np.asanyarray(color_frame.get_data())
                depth_image = np.asanyarray(depth_frame.get_data())
                h, w, _ = color_image.shape
                frame_center = w // 2

                # YOLO inference
                results = self.model(color_image, verbose=False)

                for r in results:
                    if r.boxes is None:
                        continue

                    for box in r.boxes:
                        x1, y1, x2, y2 = [int(v) for v in box.xyxy[0]]
                        cls_id = int(box.cls[0])
                        label = r.names[cls_id]

                        # Depth at center of bbox
                        cx = (x1 + x2) // 2
                        cy = (y1 + y2) // 2
                        depth_raw = depth_image[cy, cx]
                        distance = depth_raw * self.depth_scale

                        if distance <= 0 or distance > 10:
                            distance_text = "N/A"
                        else:
                            distance_text = f"{distance:.2f} m"

                        # Tentukan posisi: kiri/kanan
                        position = "Left" if cx < frame_center else "Right"

                        # Log detected object
                        self.log(f"Detected {label} at {distance_text} on {position}")

                        # Draw bbox + center + label
                        cv2.rectangle(color_image, (x1, y1), (x2, y2), (0, 255, 0), 2)
                        cv2.putText(
                            color_image,
                            f"{label} {distance_text} {position}",
                            (x1, y1 - 8),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.6,
                            (0, 255, 0),
                            2,
                        )
                        cv2.circle(color_image, (cx, cy), 4, (0, 0, 255), -1)

                # Convert to QImage for PyQt5 display
                rgb_image = cv2.cvtColor(color_image, cv2.COLOR_BGR2RGB)
                bytes_per_line = 3 * w
                qt_image = QImage(rgb_image.data, w, h, bytes_per_line, QImage.Format_RGB888)
                self.frame_ready.emit(qt_image)

            except Exception as e:
                self.log(f"[ERROR] {e}")

        self.pipeline.stop()

    def stop(self):
        self.running = False
        self.wait()


class DepthYOLOWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("RealSense YOLO Depth Viewer")
        self.resize(800, 600)

        # Video display
        self.video_label = QLabel("Starting camera...")
        self.video_label.setFixedSize(640, 480)

        # Log display
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)

        # Layout
        layout = QVBoxLayout()
        layout.addWidget(self.video_label)
        layout.addWidget(self.log_text)
        self.setLayout(layout)

        # Start camera + YOLO thread
        self.worker = DepthCameraYOLO()
        self.worker.frame_ready.connect(self.update_frame)
        self.worker.log_signal.connect(self.add_log)
        self.worker.start()

    def update_frame(self, qimg: QImage):
        self.video_label.setPixmap(QPixmap.fromImage(qimg))

    def add_log(self, text: str):
        self.log_text.append(text)

    def closeEvent(self, event):
        self.worker.stop()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = DepthYOLOWindow()
    window.show()
    sys.exit(app.exec())

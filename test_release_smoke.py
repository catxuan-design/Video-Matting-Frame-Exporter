
import os, sys, subprocess, pathlib, tempfile, unittest
import cv2
import numpy as np
from PIL import Image
from types import SimpleNamespace
from unittest import mock
import matting, video_pipeline

class ReleaseSmoke(unittest.TestCase):
    def test_matte_cutout(self):
        frame=np.full((64,64,3),(0,220,0),dtype=np.uint8)
        frame[20:44,20:44]=(40,40,220)
        out=matting.apply_matting(frame, matting.MattingSettings(mode="solid",background_bgr=(0,220,0),tolerance=0.1))
        self.assertEqual(tuple(out.shape),(64,64,4))
        self.assertEqual(int(out[0,0,3]),0)
        self.assertEqual(int(out[32,32,3]),255)

    def test_windows_media_foundation_synthetic_mp4(self):
        with tempfile.TemporaryDirectory() as name:
            path=str(pathlib.Path(name)/"fixture.mp4")
            code="import cv2,numpy as n,sys;w=cv2.VideoWriter(sys.argv[1],cv2.CAP_FFMPEG,cv2.VideoWriter_fourcc(*'mp4v'),10,(64,64));assert w.isOpened();[w.write(n.full((64,64,3),20+i*10,dtype=n.uint8)) for i in range(10)];w.release()"
            env=dict(os.environ);env.pop("OPENCV_VIDEOIO_PRIORITY_FFMPEG",None)
            subprocess.run([sys.executable,"-c",code,path],env=env,check=True)
            p=video_pipeline.probe_video(path)
            self.assertEqual((p.width,p.height),(64,64))
            c=video_pipeline.open_video(path)
            try:
                self.assertEqual(c.getBackendName(),"MSMF")
                ok, f=c.read()
                self.assertTrue(ok)
                self.assertEqual(tuple(f.shape),(64,64,3))
            finally:c.release()

if __name__=='__main__':
    unittest.main(verbosity=2)


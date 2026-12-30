"""PhotoBrain Desktop."""
import os

# numpy and scipy each reserve working memory for every processor core as they load:
# 1.5 GB on a 24-core PC. One core is as fast for what PhotoBrain asks of them
# (20,000 faces told apart: 0.35 s against 0.30 s). Has to be set before they load.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

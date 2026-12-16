# Lettuce image classification

**December 16, 2026** · This experiment classifies a supplied lettuce image
as healthy or non-healthy. It runs independently of the Pi dashboard and
gantry. No classifier output drives planting, watering or alerts.

## Start with the notebook

Open [Farmbot_CV.ipynb](Farmbot_CV.ipynb) in a Colab environment. The
[Python export](farmbot_cv.py) includes Colab uploads and notebook shell
commands, so it needs a notebook runtime. The panel and dashboard launchers
do not import it.

1. The notebook downloads the Kaggle dataset `ashishjstar/lettuce-diseases`.
   Keep the Kaggle credential file outside the repository.
2. It groups `Healthy` images into one class and the remaining categories
   into a second class, then randomly splits each source class for training,
   validation and testing.
3. It trains a Keras convolutional network and displays learning curves,
   a confusion matrix and a classification report.
4. It saves `healthy_vs_non_healthy_classifier.h5` and reloads it for an
   uploaded-image trial. Model files are excluded by the
   [repository ignore rules](../.gitignore).

The test split comes from the downloaded dataset. Accuracy on images from
the physical garden and inference performance on the Raspberry Pi remain
unverified. [Back to the system overview](../README.md)

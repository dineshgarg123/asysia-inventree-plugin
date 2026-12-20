FROM inventree/inventree:1.7.7
COPY pyproject.toml /opt/asysia/
COPY asysia_inventory/ /opt/asysia/asysia_inventory/
COPY optional_plugin/ /opt/asysia/optional_plugin/
RUN python -m pip install --no-cache-dir --no-deps /opt/asysia
COPY integration_test/*.py /opt/checks/
ENV PYTHONPATH=/opt/checks

ARG BASE
FROM ${BASE}
USER root
COPY site/ /libraries/
COPY hangeul/ /sources/hwpx/
COPY proxlsx-skill-5f659d8e27e0242577882064ab6469df7beea829/ /sources/xlsx/
COPY slide-master-d3d1240957b1f8c30788bad174d0726283c165f7/ /slide-master/
COPY --chmod=0644 author.py geometry.mjs layout.mjs /engine/
ENV PYTHONPATH=/libraries:/engine/deps PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /tmp
USER 1001:1001
ENTRYPOINT ["python3","/engine/author.py"]

FROM mcr.microsoft.com/playwright:v1.60.0-noble
COPY site /libraries
COPY export.py /export.py
ENV PYTHONPATH=/libraries PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /tmp
USER 1001:1001
ENTRYPOINT ["python3","/export.py"]

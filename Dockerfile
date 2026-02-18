# Use official Python runtime as base image
FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Copy application files
COPY wealthsync.py .
COPY requirements.txt .

# Install Python dependencies (even though we have none, keep for future)
RUN pip install --no-cache-dir -r requirements.txt

# Create data directory for database
RUN mkdir -p /data

# Expose port (Fly.io will map this)
EXPOSE 8000

# Run the application
CMD ["python", "wealthsync.py"]

import imaplib
import email
import os
import re
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime
import time
import json
from email.header import decode_header
from PyPDF2 import PdfReader
from dotenv import load_dotenv
import pytesseract
from PIL import Image
import fitz  # PyMuPDF
import sqlite3
from pathlib import Path
from analyse import analyze_invoice
from agents import OrganiseAgent

# Load environment variables
load_dotenv(os.path.join("venv", ".env"))

# Configure logging
logging.basicConfig(level=logging.DEBUG)

class InvoiceMonitor:
    def __init__(self, email_address, email_password, 
                 imap_server='imap.gmail.com', 
                 imap_port=993,
                 invoice_download_path='./invoices',
                 po_directory='./purchase_orders',
                 log_path='./invoice_monitor.log'):
        
        self.email_address = email_address
        self.email_password = email_password
        self.imap_server = imap_server
        self.imap_port = imap_port
        self.invoice_download_path = invoice_download_path
        self.po_directory = po_directory
        
        # Setup directories
        os.makedirs(invoice_download_path, exist_ok=True)
        os.makedirs(po_directory, exist_ok=True)
        
        # Initialize database
        self.db_file = 'invoices.db'
        self.init_db()
        
        # Setup logging
        self.logger = logging.getLogger(__name__)
        self.logger.setLevel(logging.DEBUG)
        
        # File handler for logging
        file_handler = RotatingFileHandler(log_path, maxBytes=10*1024*1024, backupCount=5)
        file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s: %(message)s'))
        self.logger.addHandler(file_handler)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
        self.logger.addHandler(console_handler)
        
        # Track processed emails and POs
        self.processed_emails = set()
        self.processed_pos = set()
        self.load_processed_items()

    def init_db(self):
        """Initialize SQLite database for invoices and POs"""
        with sqlite3.connect(self.db_file) as conn:
            cursor = conn.cursor()
            # Create tables if they don't exist
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    data TEXT NOT NULL,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    file_path TEXT
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS purchase_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    data TEXT NOT NULL,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    file_path TEXT
                )
            ''')
            conn.commit()

    def load_processed_items(self):
        """Load processed email IDs and PO filenames"""
        try:
            if os.path.exists('processed_items.json'):
                with open('processed_items.json', 'r') as f:
                    data = json.load(f)
                    self.processed_emails = set(data.get('emails', []))
                    self.processed_pos = set(data.get('pos', []))
        except Exception as e:
            self.logger.error(f"Error loading processed items: {e}")

    def save_processed_items(self):
        """Save processed email IDs and PO filenames"""
        try:
            with open('processed_items.json', 'w') as f:
                json.dump({
                    'emails': list(self.processed_emails),
                    'pos': list(self.processed_pos)
                }, f)
        except Exception as e:
            self.logger.error(f"Error saving processed items: {e}")

    def connect_to_mailbox(self, retries=3, delay=60):
        """Establish IMAP connection with retries"""
        for attempt in range(1, retries + 1):
            try:
                mail = imaplib.IMAP4_SSL(self.imap_server, self.imap_port)
                mail.login(self.email_address, self.email_password)
                return mail
            except Exception as e:
                self.logger.error(f"Connection failed (attempt {attempt}/{retries}): {e}")
                if attempt < retries:
                    time.sleep(delay)
        return None

    def is_invoice(self, text):
        """Check if text contains invoice information using Gemini AI"""
        try:
            import google.generativeai as genai
            genai.configure(api_key=os.getenv('GEMINI_API_KEY'))
            model = genai.GenerativeModel('gemini-1.5-flash')
            
            prompt = f"""Analyze if this text contains invoice information. 
            Respond ONLY with 'YES' or 'NO':\n\n{text[:10000]}"""
            
            response = model.generate_content(prompt)
            return response.text.strip().upper() == 'YES'
        except Exception as e:
            self.logger.error(f"Gemini error: {e}")
            # Fallback to simple check
            return any(term in text.lower() for term in ['invoice', 'bill', 'receipt'])

    def extract_text_from_file(self, filepath):
        """Extract text from PDF/image file with fallbacks"""
        self.logger.debug(f"Starting text extraction from: {filepath}")
        try:
            if filepath.endswith('.pdf'):
                # Try PyMuPDF first
                try:
                    self.logger.debug("Attempting PyMuPDF extraction")
                    doc = fitz.open(filepath)
                    text = "\n".join([page.get_text() for page in doc])
                    self.logger.debug(f"PyMuPDF extraction successful, {len(text)} characters")
                    return text
                except Exception as e:
                    self.logger.warning(f"PyMuPDF failed: {e}, trying PyPDF2")
                    # Try PyPDF2
                    try:
                        reader = PdfReader(filepath)
                        text = "\n".join(page.extract_text() for page in reader.pages if page.extract_text())
                        self.logger.debug(f"PyPDF2 extraction successful, {len(text)} characters")
                        return text
                    except Exception as e2:
                        self.logger.warning(f"PyPDF2 failed: {e2}, falling back to OCR")
                        # Fallback to OCR
                        return self.extract_text_from_pdf_with_ocr(filepath)
            else:
                # Handle images with OCR
                self.logger.debug("Attempting OCR on image file")
                text = pytesseract.image_to_string(Image.open(filepath))
                self.logger.debug(f"OCR extraction successful, {len(text)} characters")
                return text
        except Exception as e:
            self.logger.error(f"Text extraction failed for {filepath}: {e}")
            return ""

    def extract_text_from_pdf_with_ocr(self, pdf_path):
        """Extract text from PDF using OCR"""
        try:
            from pdf2image import convert_from_path
            pages = convert_from_path(pdf_path)
            return "\n".join(pytesseract.image_to_string(page) for page in pages)
        except Exception as e:
            self.logger.error(f"OCR failed: {e}")
            return ""

    def process_email_attachments(self, email_message):
        """Process attachments in an email"""
        processed_files = []
        for part in email_message.walk():
            filename = part.get_filename()
            if filename and filename.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg')):
                filepath = os.path.join(self.invoice_download_path, filename)
                with open(filepath, 'wb') as f:
                    f.write(part.get_payload(decode=True))
                
                # Extract text and log it
                text = self.extract_text_from_file(filepath)
                
                # Log the extracted text (truncated for readability)
                self.logger.info(f"Extracted text from {filename}:")
                self.logger.info(f"--- START EXTRACTED TEXT ---")
                self.logger.info(text[:2000] + "..." if len(text) > 2000 else text)
                self.logger.info(f"--- END EXTRACTED TEXT ---")
                self.logger.info(f"Total text length: {len(text)} characters")
                
                if self.is_invoice(text):
                    # Process invoice
                    self.logger.info(f"File {filename} identified as invoice")
                    analyzed = analyze_invoice(text)
                    self.logger.debug(f"Analyzed invoice data: {analyzed}")
                    
                    organised = OrganiseAgent().run(analyzed)
                    self.logger.debug(f"Organized invoice data: {organised}")
                    
                    self.store_invoice(organised, filepath)
                    processed_files.append(filepath)
                else:
                    # Not an invoice - delete file
                    self.logger.info(f"File {filename} NOT identified as invoice - deleting")
                    os.remove(filepath)
        return processed_files

    def store_invoice(self, invoice_data, file_path=None):
        """Store invoice data in database with proper JSON handling"""
        try:
            # Ensure the data is properly formatted JSON
            if not isinstance(invoice_data, dict):
                invoice_data = {}
            
            # Convert to JSON string with consistent formatting
            json_data = json.dumps(invoice_data, indent=2)
            
            with sqlite3.connect(self.db_file) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO invoices (data, file_path) VALUES (?, ?)",
                    (json_data, file_path)
                )
                conn.commit()
            self.logger.info(f"Invoice stored in database: {invoice_data.get('Invoice ID')}")
        except Exception as e:
            self.logger.error(f"Failed to store invoice: {e}")

    def store_po(self, po_data, file_path=None):
        """Store PO data in database with proper JSON handling"""
        try:
            # Ensure the data is properly formatted
            if not isinstance(po_data, dict):
                po_data = {}
            
            # Convert to JSON string with consistent formatting
            json_data = json.dumps(po_data, indent=2)
            
            with sqlite3.connect(self.db_file) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO purchase_orders (data, file_path) VALUES (?, ?)",
                    (json_data, file_path)
                )
                conn.commit()
            self.logger.info(f"PO stored in database: {po_data.get('PO ID')}")
        except Exception as e:
            self.logger.error(f"Failed to store PO: {e}")

    def monitor_emails(self):
        """Monitor email inbox for new invoices"""
        self.logger.debug("Connecting to mailbox...")
        mail = self.connect_to_mailbox()
        if not mail:
            self.logger.error("Failed to connect to mailbox")
            return False

        try:
            self.logger.debug("Selecting INBOX...")
            status, _ = mail.select("INBOX")
            if status != 'OK':
                self.logger.error("Failed to select INBOX")
                return False

            status, messages = mail.search(None, 'UNSEEN')
            if status != 'OK':
                self.logger.error("Failed to search emails")
                return False

            if not messages[0]:
                self.logger.info("No new emails found")
                return True

            message_ids = messages[0].split()
            self.logger.info(f"Found {len(message_ids)} new emails to process")
            
            for num in message_ids:
                status, msg_data = mail.fetch(num, '(RFC822)')
                if status != 'OK':
                    self.logger.warning(f"Failed to fetch email {num}")
                    continue

                email_message = email.message_from_bytes(msg_data[0][1])
                message_id = email_message.get("Message-ID", "")
                
                if message_id not in self.processed_emails:
                    self.logger.info(f"Processing email {num} with ID {message_id}")
                    self.processed_emails.add(message_id)
                    processed_files = self.process_email_attachments(email_message)
                    self.logger.info(f"Processed {len(processed_files)} attachments from email {num}")
                else:
                    self.logger.debug(f"Email {num} already processed")

            mail.logout()
            self.save_processed_items()
            return True
        except Exception as e:
            self.logger.error(f"Email monitoring error: {e}")
            try:
                mail.logout()
            except:
                pass
            return False

    def monitor_pos(self):
        """Monitor PO directory for new files"""
        current_files = set(os.listdir(self.po_directory))
        new_files = current_files - self.processed_pos
        
        self.logger.info(f"Found {len(new_files)} new PO files to process")
        
        for filename in new_files:
            filepath = os.path.join(self.po_directory, filename)
            if filename.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg')):
                self.logger.info(f"Processing PO file: {filename}")
                
                text = self.extract_text_from_file(filepath)
                
                # Log the extracted text from PO
                self.logger.info(f"Extracted text from PO {filename}:")
                self.logger.info(f"--- START PO EXTRACTED TEXT ---")
                self.logger.info(text[:2000] + "..." if len(text) > 2000 else text)
                self.logger.info(f"--- END PO EXTRACTED TEXT ---")
                
                analyzed = analyze_invoice(text)
                self.logger.debug(f"Analyzed PO data: {analyzed}")
                
                organised = OrganiseAgent().run(analyzed)
                self.logger.debug(f"Organized PO data: {organised}")
                
                self.store_po(organised, filepath)
                self.processed_pos.add(filename)
        
        if new_files:
            self.save_processed_items()

    def run(self):
        """Main monitoring loop"""
        self.logger.info("Starting invoice and PO monitoring system")
        try:
            while True:
                # Check emails first
                self.logger.info("Checking for new emails...")
                email_result = self.monitor_emails()
                if email_result:
                    self.logger.info("Email check completed")
                else:
                    self.logger.warning("Email check failed")
                
                # Then check POs
                self.logger.info("Checking for new POs...")
                self.monitor_pos()
                
                time.sleep(60)  # Check every 60 seconds
        except KeyboardInterrupt:
            self.logger.info("Shutting down monitoring system")
            self.save_processed_items()

def main():
    email_address = os.getenv('EMAIL_ADDRESS')
    email_password = os.getenv('EMAIL_PASSWORD')
    
    if not email_address or not email_password:
        raise ValueError("Email credentials not found in environment variables")
    
    monitor = InvoiceMonitor(
        email_address=email_address,
        email_password=email_password
    )
    monitor.run()

if __name__ == '__main__':
    main()
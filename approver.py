import smtplib
import csv
import sqlite3
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from dotenv import load_dotenv
import logging
from datetime import datetime

# Load environment variables
load_dotenv()

class ApproverInterface:
    def __init__(self, db_path='invoices.db'):
        self.db_path = db_path
        self.smtp_server = os.getenv('SMTP_SERVER', 'smtp.gmail.com')
        self.smtp_port = int(os.getenv('SMTP_PORT', 587))
        self.sender_email = os.getenv('EMAIL_ADDRESS')
        self.sender_password = os.getenv('EMAIL_PASSWORD')
        self.approver_email = os.getenv('APPROVER_EMAIL')
        self.setup_logging()

    def setup_logging(self):
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s'
        )
        self.logger = logging.getLogger(__name__)

    def get_validation_results(self):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT *
                FROM validation_results
                ORDER BY validated_at DESC
            ''')
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            return columns, results

    def generate_csv(self, filename, columns, results):
        with open(filename, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(columns)
            writer.writerows(results)
        return filename

    def send_email(self):
        if not all([self.sender_email, self.sender_password, self.approver_email]):
            self.logger.error("Email configuration incomplete")
            return False

        try:
            # Get all validation results
            columns, results = self.get_validation_results()

            # Generate CSV file
            csv_filename = self.generate_csv("validation_results.csv", columns, results)

            # Email setup
            msg = MIMEMultipart()
            msg['From'] = self.sender_email
            msg['To'] = self.approver_email
            msg['Subject'] = f"Invoice Validation Summary - {datetime.now().strftime('%Y-%m-%d %H:%M')}"

            body = f"""Dear Approver,

Please find attached the complete Invoice Validation Report containing {len(results)} records.

Regards,
Aixplora Invoice Intelligence System"""

            msg.attach(MIMEText(body, 'plain'))

            # Attach CSV file
            with open(csv_filename, 'rb') as f:
                part = MIMEApplication(f.read(), Name=os.path.basename(csv_filename))
                part['Content-Disposition'] = f'attachment; filename="{os.path.basename(csv_filename)}"'
                msg.attach(part)

            # Send email
            with smtplib.SMTP(self.smtp_server, self.smtp_port) as server:
                server.starttls()
                server.login(self.sender_email, self.sender_password)
                server.send_message(msg)

            self.logger.info(f"Email sent to {self.approver_email} with {len(results)} validation records")
            return True

        except Exception as e:
            self.logger.error(f"Failed to send email: {e}")
            return False

        finally:
            # Cleanup temp file
            if 'csv_filename' in locals() and os.path.exists(csv_filename):
                os.remove(csv_filename)

def main():
    approver = ApproverInterface()
    approver.send_email()

if __name__ == '__main__':
    main()
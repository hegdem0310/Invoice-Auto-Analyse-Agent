from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.templating import Jinja2Templates
from fastapi.requests import Request
from pydantic import BaseModel
import sqlite3
import json
import logging
from datetime import datetime
import os
from pathlib import Path
import asyncio
import shutil
from database_manager import DatabaseManager
from approver import ApproverInterface
from email_monitor import InvoiceMonitor

# Pydantic models for request bodies
class DeleteFileRequest(BaseModel):
    file_path: str

class DeleteFolderRequest(BaseModel):
    folder_path: str

# Initialize FastAPI app
app = FastAPI(title="Aixplora Invoice Intelligence System", version="1.0.0")

# Setup templates and static files
templates = Jinja2Templates(directory="templates")

# Initialize components
db_manager = DatabaseManager()
approver = ApproverInterface()

# Global monitoring state - declared at module level
monitoring_active = False
monitor_task = None

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def organize_validated_pairs(db_path='invoices.db', output_dir='PO-Invoice'):
    """Organize validated invoice-PO pairs into folders"""
    os.makedirs(output_dir, exist_ok=True)

    with sqlite3.connect(db_path) as conn:
        cursor = conn.cursor()

        # Get all validated pairs with non-null common_key
        cursor.execute('''
            SELECT v.invoice_id, v.po_id, v.common_key,
                   i.file_path as invoice_path,
                   p.file_path as po_path
            FROM validation_results v
            JOIN invoices i ON v.invoice_id IS NOT NULL AND (
                json_extract(i.data, '$.Invoice ID') = v.invoice_id OR
                json_extract(i.data, '$.Order ID') = v.invoice_id
            )
            JOIN purchase_orders p ON v.po_id IS NOT NULL AND 
                json_extract(p.data, '$.PO ID') = v.po_id
            WHERE v.common_key IS NOT NULL
        ''')
        rows = cursor.fetchall()
        if not rows:
            logger.info("No validated invoice-PO pairs with common keys found.")
            return

        for invoice_id, po_id, common_key, invoice_fp, po_fp in rows:
            try:
                # Use po_id as fallback folder name
                folder_name = "".join(c for c in (po_id or invoice_id) if c.isalnum() or c in ('-', '_'))
                pair_folder = os.path.join(output_dir, folder_name)
                os.makedirs(pair_folder, exist_ok=True)

                # Normalize slashes
                invoice_fp = invoice_fp.replace('\\', os.sep).replace('/', os.sep)
                po_fp = po_fp.replace('\\', os.sep).replace('/', os.sep)

                # Copy invoice file
                if os.path.exists(invoice_fp):
                    shutil.copy2(invoice_fp, os.path.join(pair_folder, os.path.basename(invoice_fp)))
                    logger.info(f"Copied invoice: {invoice_fp}")
                else:
                    logger.warning(f"Invoice file not found: {invoice_fp}")

                # Copy PO file
                if os.path.exists(po_fp):
                    shutil.copy2(po_fp, os.path.join(pair_folder, os.path.basename(po_fp)))
                    logger.info(f"Copied PO: {po_fp}")
                else:
                    logger.warning(f"PO file not found: {po_fp}")

            except Exception as e:
                logger.error(f"Error while processing pair (Invoice: {invoice_id}, PO: {po_id}): {e}")

        logger.info("Finished organizing validated PO-Invoice pairs.")

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    """Main dashboard page"""
    return templates.TemplateResponse("dashboard.html", {"request": request})

@app.get("/api/stats")
async def get_stats():
    """Get system statistics"""
    try:
        with sqlite3.connect('invoices.db') as conn:
            cursor = conn.cursor()
            
            # Get invoice count
            cursor.execute("SELECT COUNT(*) FROM invoices")
            invoice_count = cursor.fetchone()[0]
            
            # Get PO count
            cursor.execute("SELECT COUNT(*) FROM purchase_orders")
            po_count = cursor.fetchone()[0]
            
            # Get validation results
            cursor.execute("SELECT COUNT(*) FROM validation_results WHERE validation_result = 'Validated'")
            validated_count = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM validation_results WHERE validation_result = 'Discrepancy'")
            discrepancy_count = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM validation_results WHERE validation_result = 'No Matching PO'")
            no_match_count = cursor.fetchone()[0]
            
            return {
                "invoices": invoice_count,
                "purchase_orders": po_count,
                "validated": validated_count,
                "discrepancies": discrepancy_count,
                "no_matches": no_match_count,
                "monitoring_active": monitoring_active
            }
    except Exception as e:
        logger.error(f"Error getting stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/validation-results")
async def get_validation_results():
    """Get all validation results"""
    try:
        with sqlite3.connect('invoices.db') as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT * FROM validation_results 
                ORDER BY validated_at DESC
            ''')
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            
            # Convert to list of dictionaries
            data = []
            for row in results:
                record = dict(zip(columns, row))
                data.append(record)
            
            return {"data": data}
    except Exception as e:
        logger.error(f"Error getting validation results: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/invoices")
async def get_invoices():
    """Get all invoices"""
    try:
        with sqlite3.connect('invoices.db') as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, data, processed_at, file_path FROM invoices ORDER BY processed_at DESC")
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            
            data = []
            for row in results:
                record = dict(zip(columns, row))
                # Add file_name by extracting from file_path
                record['file_name'] = os.path.basename(record['file_path'])
                # Parse JSON data
                try:
                    parsed = json.loads(record['data'])
                    # Ensure consistent field names
                    if 'Order ID' in parsed and 'Invoice ID' not in parsed:
                        parsed['Invoice ID'] = parsed['Order ID']
                    record['parsed_data'] = parsed
                except:
                    record['parsed_data'] = {}
                data.append(record)
            
            return {"data": data}
    except Exception as e:
        logger.error(f"Error getting invoices: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/purchase-orders")
async def get_purchase_orders():
    """Get all purchase orders"""
    try:
        with sqlite3.connect('invoices.db') as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, data, processed_at, file_path FROM purchase_orders ORDER BY processed_at DESC")
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            
            data = []
            for row in results:
                record = dict(zip(columns, row))
                # Add file_name by extracting from file_path
                record['file_name'] = os.path.basename(record['file_path'])
                # Parse JSON data
                try:
                    record['parsed_data'] = json.loads(record['data'])
                except:
                    record['parsed_data'] = {}
                data.append(record)
            
            return {"data": data}
    except Exception as e:
        logger.error(f"Error getting purchase orders: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/run-validation")
async def run_validation(background_tasks: BackgroundTasks):
    """Run validation process"""
    try:
        background_tasks.add_task(validation_task)
        return {"message": "Validation process started", "status": "success"}
    except Exception as e:
        logger.error(f"Error starting validation: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/pair-invoice-pos")
async def pair_invoice_pos(background_tasks: BackgroundTasks):
    """Pair invoices with POs and organize into folders"""
    try:
        background_tasks.add_task(pairing_task)
        return {"message": "Invoice-PO pairing process started", "status": "success"}
    except Exception as e:
        logger.error(f"Error starting pairing: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def pairing_task():
    """Background task for pairing invoices with POs"""
    try:
        logger.info("Starting invoice-PO pairing process...")
        organize_validated_pairs()
        logger.info("Invoice-PO pairing process completed")
    except Exception as e:
        logger.error(f"Pairing task error: {e}")

@app.get("/api/folders")
async def get_folders():
    """Get contents of PO-Invoice, invoices, and purchase_orders folders"""
    try:
        folders_data = {}
        
        # Get PO-Invoice pairs
        po_invoice_dir = "PO-Invoice"
        if os.path.exists(po_invoice_dir):
            pairs = []
            for folder_name in os.listdir(po_invoice_dir):
                folder_path = os.path.join(po_invoice_dir, folder_name)
                if os.path.isdir(folder_path):
                    files = []
                    for file_name in os.listdir(folder_path):
                        file_path = os.path.join(folder_path, file_name)
                        if os.path.isfile(file_path):
                            files.append({
                                "name": file_name,
                                "path": file_path,
                                "size": os.path.getsize(file_path)
                            })
                    pairs.append({
                        "folder": folder_name,
                        "files": files
                    })
            folders_data["po_invoice_pairs"] = pairs
        else:
            folders_data["po_invoice_pairs"] = []
        
        # Get invoices folder contents
        invoices_dir = "invoices"
        if os.path.exists(invoices_dir):
            files = []
            for file_name in os.listdir(invoices_dir):
                file_path = os.path.join(invoices_dir, file_name)
                if os.path.isfile(file_path):
                    files.append({
                        "name": file_name,
                        "path": file_path,
                        "size": os.path.getsize(file_path)
                    })
            folders_data["invoices"] = files
        else:
            folders_data["invoices"] = []
        
        # Get purchase_orders folder contents
        pos_dir = "purchase_orders"
        if os.path.exists(pos_dir):
            files = []
            for file_name in os.listdir(pos_dir):
                file_path = os.path.join(pos_dir, file_name)
                if os.path.isfile(file_path):
                    files.append({
                        "name": file_name,
                        "path": file_path,
                        "size": os.path.getsize(file_path)
                    })
            folders_data["purchase_orders"] = files
        else:
            folders_data["purchase_orders"] = []
        
        return folders_data
    except Exception as e:
        logger.error(f"Error getting folders: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/download/{file_path:path}")
async def download_file(file_path: str):
    """Download a file"""
    try:
        # Normalize the file path
        normalized_path = os.path.normpath(file_path)
        
        if not os.path.exists(normalized_path):
            raise HTTPException(status_code=404, detail="File not found")
        
        # Security check - ensure file is within allowed directories
        allowed_dirs = ['PO-Invoice', 'invoices', 'purchase_orders']
        if not any(normalized_path.startswith(dir_name) for dir_name in allowed_dirs):
            raise HTTPException(status_code=403, detail="Access denied")
        
        return FileResponse(
            path=normalized_path,
            filename=os.path.basename(normalized_path),
            media_type='application/octet-stream'
        )
    except Exception as e:
        logger.error(f"Error downloading file: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/delete-file")
async def delete_file(request: DeleteFileRequest):
    """Delete a file"""
    try:
        file_path = request.file_path
        
        # Normalize the file path
        normalized_path = os.path.normpath(file_path)
        
        if not os.path.exists(normalized_path):
            raise HTTPException(status_code=404, detail="File not found")
        
        # Security check - ensure file is within allowed directories
        allowed_dirs = ['PO-Invoice', 'invoices', 'purchase_orders']
        if not any(normalized_path.startswith(dir_name) for dir_name in allowed_dirs):
            raise HTTPException(status_code=403, detail="Access denied")
        
        # Check if it's actually a file
        if not os.path.isfile(normalized_path):
            raise HTTPException(status_code=400, detail="Path is not a file")
        
        os.remove(normalized_path)
        logger.info(f"Deleted file: {normalized_path}")
        return {"message": "File deleted successfully", "status": "success"}
    except Exception as e:
        logger.error(f"Error deleting file: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/delete-folder")
async def delete_folder(request: DeleteFolderRequest):
    """Delete a folder and all its contents"""
    try:
        folder_path = request.folder_path
        
        # Normalize the folder path
        normalized_path = os.path.normpath(folder_path)
        
        if not os.path.exists(normalized_path):
            raise HTTPException(status_code=404, detail="Folder not found")
        
        # Security check - ensure folder is within allowed directories
        allowed_dirs = ['PO-Invoice', 'invoices', 'purchase_orders']
        if not any(normalized_path.startswith(dir_name) for dir_name in allowed_dirs):
            raise HTTPException(status_code=403, detail="Access denied")
        
        # Check if it's actually a directory
        if not os.path.isdir(normalized_path):
            raise HTTPException(status_code=400, detail="Path is not a directory")
        
        # Don't allow deletion of root folders
        if normalized_path in allowed_dirs:
            raise HTTPException(status_code=403, detail="Cannot delete root directories")
        
        shutil.rmtree(normalized_path)
        logger.info(f"Deleted folder: {normalized_path}")
        return {"message": "Folder deleted successfully", "status": "success"}
    except Exception as e:
        logger.error(f"Error deleting folder: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def validation_task():
    """Background task for validation"""
    try:
        logger.info("Starting validation process...")
        db_manager.run_validation(clear_first=True)
        logger.info("Validation process completed")
    except Exception as e:
        logger.error(f"Validation task error: {e}")

@app.post("/api/send-report")
async def send_report(background_tasks: BackgroundTasks):
    """Send validation report via email"""
    try:
        background_tasks.add_task(email_task)
        return {"message": "Email report initiated", "status": "success"}
    except Exception as e:
        logger.error(f"Error sending report: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def email_task():
    """Background task for sending email"""
    try:
        logger.info("Sending email report...")
        success = approver.send_email()
        if success:
            logger.info("Email report sent successfully")
        else:
            logger.error("Failed to send email report")
    except Exception as e:
        logger.error(f"Email task error: {e}")

@app.post("/api/start-monitoring")
async def start_monitoring():
    """Start email monitoring"""
    global monitoring_active, monitor_task
    
    try:
        if monitoring_active:
            return {"message": "Monitoring already active", "status": "info"}
        
        # Get email credentials from environment
        email_address = os.getenv('EMAIL_ADDRESS')
        email_password = os.getenv('EMAIL_PASSWORD')
        
        if not email_address or not email_password:
            raise HTTPException(status_code=400, detail="Email credentials not configured")
        
        monitoring_active = True
        monitor_task = asyncio.create_task(monitoring_task())
        
        return {"message": "Email monitoring started", "status": "success"}
    except Exception as e:
        logger.error(f"Error starting monitoring: {e}")
        monitoring_active = False
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/stop-monitoring")
async def stop_monitoring():
    """Stop email monitoring"""
    global monitoring_active, monitor_task
    
    try:
        if not monitoring_active:
            return {"message": "Monitoring not active", "status": "info"}
        
        monitoring_active = False
        if monitor_task:
            monitor_task.cancel()
            try:
                await monitor_task
            except asyncio.CancelledError:
                pass
            monitor_task = None
        
        return {"message": "Email monitoring stopped", "status": "success"}
    except Exception as e:
        logger.error(f"Error stopping monitoring: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def monitoring_task():
    """Background monitoring task"""
    global monitoring_active
    
    try:
        email_address = os.getenv('EMAIL_ADDRESS')
        email_password = os.getenv('EMAIL_PASSWORD')
        
        monitor = InvoiceMonitor(
            email_address=email_address,
            email_password=email_password
        )
        
        while monitoring_active:
            try:
                # Check emails
                monitor.monitor_emails()
                # Check POs
                monitor.monitor_pos()
                # Wait 60 seconds before next check
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Monitoring error: {e}")
                await asyncio.sleep(30)  # Wait before retry
                
    except Exception as e:
        logger.error(f"Monitoring task error: {e}")
    finally:
        monitoring_active = False

@app.delete("/api/clear-data")
async def clear_data():
    """Clear all validation results"""
    try:
        db_manager.clear_validation_results()
        return {"message": "Validation results cleared", "status": "success"}
    except Exception as e:
        logger.error(f"Error clearing data: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
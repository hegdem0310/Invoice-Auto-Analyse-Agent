import sqlite3
from typing import List, Dict, Optional, Tuple
from agents import ValidationAgent
import logging
from datetime import datetime

class DatabaseManager:
    def __init__(self, db_path: str = 'invoices.db'):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.va = ValidationAgent()
        self._init_db()
        self.setup_logging()

    def setup_logging(self):
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s'
        )
        self.logger = logging.getLogger(__name__)

    def _init_db(self):
        """Initialize database with validation table if not exists"""
        with self.conn:
            cursor = self.conn.cursor()
            
            # Create validation table if not exists
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS validation_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invoice_id TEXT NOT NULL,
                    po_id TEXT,
                    common_key TEXT,
                    invoice_amount REAL,
                    po_amount REAL,
                    validation_result TEXT,
                    validated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(invoice_id, po_id)  -- Prevent duplicate validations
                )
            ''')
            self.conn.commit()

    def get_all_invoices(self) -> List[Dict]:
        """Retrieve all invoices from database"""
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute('SELECT id, data FROM invoices')
            return [{'id': row[0], **self._parse_json_data(row[1])} for row in cursor.fetchall()]

    def get_all_pos(self) -> List[Dict]:
        """Retrieve all POs from database"""
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute('SELECT id, data FROM purchase_orders')
            return [{'id': row[0], **self._parse_json_data(row[1])} for row in cursor.fetchall()]

    def _parse_json_data(self, json_str: str) -> Dict:
        """Super robust JSON parsing that handles all edge cases"""
        import json
        import ast
        
        if not json_str or not isinstance(json_str, str):
            return {}
        
        try:
            # First try normal JSON parsing
            return json.loads(json_str)
        except json.JSONDecodeError:
            try:
                # Try handling malformed JSON with single quotes
                return json.loads(json_str.replace("'", "\""))
            except:
                try:
                    # Try evaluating as Python literal
                    return ast.literal_eval(json_str)
                except:
                    try:
                        # Last resort - handle tuple-like strings
                        if json_str.startswith('(') and json_str.endswith(')'):
                            json_str = json_str.replace('(', '{').replace(')', '}')
                            return json.loads(json_str)
                    except:
                        self.logger.error(f"Failed to parse data: {json_str[:100]}...")
                        return {}
        return {}

    def get_unvalidated_invoices(self) -> List[Dict]:
        """Get invoices that haven't been validated yet - return flattened structure"""
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute('''
                SELECT id, data 
                FROM invoices
                WHERE id NOT IN (
                    SELECT DISTINCT invoice_id 
                    FROM validation_results
                    WHERE invoice_id IS NOT NULL
                )
            ''')
            results = []
            for row in cursor.fetchall():
                data = self._parse_json_data(row[1])
                if data:  # Only include if we successfully parsed data
                    # Return flattened structure with db_id separate
                    invoice_record = data.copy()
                    invoice_record['db_id'] = row[0]  # Add database ID
                    results.append(invoice_record)
                else:
                    self.logger.warning(f"Could not parse data for invoice ID {row[0]}")
            return results

    def get_unvalidated_pos(self) -> List[Dict]:
        """Get POs that haven't been validated against any invoice"""
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute('''
                SELECT p.id, p.data 
                FROM purchase_orders p
                LEFT JOIN validation_results v ON p.data LIKE '%' || v.po_id || '%'
                WHERE v.po_id IS NULL
            ''')
            return [{'id': row[0], **self._parse_json_data(row[1])} for row in cursor.fetchall()]

    def find_matching_po(self, invoice_data: Dict) -> Optional[Dict]:
        """Find the CORRECT matching PO for an invoice using proper key matching"""
        all_pos = self.get_all_pos()
        
        self.logger.debug(f"Looking for PO match for invoice: {invoice_data}")
        
        # Get potential matching keys from invoice
        invoice_po_id = invoice_data.get('PO ID', '').strip()
        invoice_order_id = invoice_data.get('Order ID', '').strip()
        invoice_id = invoice_data.get('Invoice ID', '').strip()
        
        for po in all_pos:
            # Remove the 'id' key to get clean PO data
            po_data = {k: v for k, v in po.items() if k != 'id'}
            
            po_po_id = po_data.get('PO ID', '').strip()
            po_order_id = po_data.get('Order ID', '').strip()
            po_invoice_id = po_data.get('Invoice ID', '').strip()
            
            self.logger.debug(f"Comparing with PO: {po_data}")
            
            # Priority matching logic:
            # 1. Invoice PO ID matches PO PO ID (highest priority)
            if invoice_po_id and po_po_id and invoice_po_id == po_po_id:
                self.logger.info(f"Match found: Invoice PO ID '{invoice_po_id}' == PO PO ID '{po_po_id}'")
                return po
            
            # 2. Invoice Order ID matches PO Order ID
            if invoice_order_id and po_order_id and invoice_order_id == po_order_id:
                self.logger.info(f"Match found: Invoice Order ID '{invoice_order_id}' == PO Order ID '{po_order_id}'")
                return po
            
            # 3. Invoice ID matches PO Invoice ID (cross-reference)
            if invoice_id and po_invoice_id and invoice_id == po_invoice_id:
                self.logger.info(f"Match found: Invoice ID '{invoice_id}' == PO Invoice ID '{po_invoice_id}'")
                return po
        
        self.logger.info(f"No matching PO found for invoice with PO ID: '{invoice_po_id}', Order ID: '{invoice_order_id}'")
        return None

    def validate_invoice_po_pair(self, invoice_data: Dict, po_data: Dict) -> Dict:
        """Validate invoice-PO pair with proper common key detection"""
        
        # Find the actual common key that caused the match
        common_key = None
        common_value = None
        
        # Check which key was the match
        invoice_po_id = invoice_data.get('PO ID', '').strip()
        invoice_order_id = invoice_data.get('Order ID', '').strip()
        invoice_id = invoice_data.get('Invoice ID', '').strip()
        
        po_po_id = po_data.get('PO ID', '').strip()
        po_order_id = po_data.get('Order ID', '').strip()
        po_invoice_id = po_data.get('Invoice ID', '').strip()
        
        if invoice_po_id and po_po_id and invoice_po_id == po_po_id:
            common_key = 'PO ID'
            common_value = invoice_po_id
        elif invoice_order_id and po_order_id and invoice_order_id == po_order_id:
            common_key = 'Order ID'
            common_value = invoice_order_id
        elif invoice_id and po_invoice_id and invoice_id == po_invoice_id:
            common_key = 'Invoice ID'
            common_value = invoice_id
        
        # Helper function to clean and convert amount strings to float
        def clean_amount(amount_str):
            """Convert currency string to float"""
            if not amount_str:
                return None
            try:
                # Remove currency symbols, spaces, and commas
                cleaned = str(amount_str).replace('$', '').replace(',', '').replace(' ', '').strip()
                return float(cleaned) if cleaned else None
            except (TypeError, ValueError):
                return None
        
        # Get original amounts with currency symbols
        inv_amount_original = invoice_data.get('Total Amount')
        po_amount_original = po_data.get('Total Amount')
        
        # Clean amounts for numeric comparison
        inv_amount_numeric = clean_amount(inv_amount_original)
        po_amount_numeric = clean_amount(po_amount_original)
        
        # Validate amounts
        if inv_amount_numeric is not None and po_amount_numeric is not None:
            amount_valid = abs(inv_amount_numeric - po_amount_numeric) < 0.01
        else:
            amount_valid = False
        
        return {
            'invoice_id': invoice_data.get('Invoice ID'),
            'po_id': po_data.get('PO ID'),
            'common_key': common_key,
            'invoice_amount': inv_amount_original,  # Keep original format with symbols
            'po_amount': po_amount_original,        # Keep original format with symbols
            'validation_result': 'Validated' if amount_valid else 'Discrepancy'
        }

    def save_validation_result(self, result: Dict):
        """Save validation result to database"""
        try:
            with self.conn:
                cursor = self.conn.cursor()
                cursor.execute('''
                    INSERT OR REPLACE INTO validation_results (
                        invoice_id, po_id, common_key, 
                        invoice_amount, po_amount, validation_result
                    ) VALUES (?, ?, ?, ?, ?, ?)
                ''', (
                    result['invoice_id'],
                    result['po_id'],
                    result['common_key'],
                    result['invoice_amount'],
                    result['po_amount'],
                    result['validation_result']
                ))
                self.conn.commit()
                self.logger.info(f"Saved validation result for Invoice {result['invoice_id']}")
        except Exception as e:
            self.logger.error(f"Failed to save validation result: {e}")

    def clear_validation_results(self):
        """Clear all validation results to start fresh"""
        try:
            with self.conn:
                cursor = self.conn.cursor()
                cursor.execute('DELETE FROM validation_results')
                self.conn.commit()
                self.logger.info("Cleared all validation results")
        except Exception as e:
            self.logger.error(f"Failed to clear validation results: {e}")

    def run_validation(self, clear_first=True):
        """Main validation workflow with complete error handling"""
        if clear_first:
            self.clear_validation_results()
            
        self.logger.info("Starting validation process...")
        
        invoices = self.get_unvalidated_invoices()
        if not invoices:
            self.logger.info("No unvalidated invoices found")
            return
        
        self.logger.info(f"Found {len(invoices)} unvalidated invoices")
        validation_count = 0
        
        for invoice_data in invoices:
            try:
                # invoice_data is now flattened, no need to access ['data']
                if not isinstance(invoice_data, dict):
                    self.logger.warning(f"Invalid invoice data type: {type(invoice_data)}")
                    continue
                    
                # Get invoice identifier (try multiple fields)
                invoice_id = invoice_data.get('Invoice ID', '').strip()
                if not invoice_id:
                    # Try to use Order ID as fallback identifier
                    order_id = invoice_data.get('Order ID', '').strip()
                    if order_id:
                        invoice_id = f"ORDER-{order_id}"
                    else:
                        self.logger.warning(f"No valid identifier found in: {invoice_data}")
                        continue
                    
                self.logger.info(f"Processing invoice: {invoice_id}")
                
                # Find matching PO
                matching_po = self.find_matching_po(invoice_data)
                if not matching_po:
                    self.logger.info(f"No matching PO found for invoice {invoice_id}")
                    # Still save the result to mark it as processed
                    self.save_validation_result({
                        'invoice_id': invoice_id,
                        'po_id': None,
                        'common_key': None,
                        'invoice_amount': invoice_data.get('Total Amount'),
                        'po_amount': None,
                        'validation_result': 'No Matching PO'
                    })
                    continue
                    
                # Validate the pair - remove 'id' from PO data
                po_data = {k: v for k, v in matching_po.items() if k != 'id'}
                result = self.validate_invoice_po_pair(invoice_data, po_data)
                
                # Use the original invoice_id for saving
                result['invoice_id'] = invoice_id
                self.save_validation_result(result)
                validation_count += 1
                
                self.logger.info(f"Validated invoice {invoice_id} against PO {result.get('po_id')}: {result.get('validation_result')} (Key: {result.get('common_key')})")
                
            except Exception as e:
                self.logger.error(f"Error validating invoice {invoice_data.get('Invoice ID', 'Unknown')}: {str(e)}")
                continue
        
        self.logger.info(f"Validation completed. Processed {validation_count} pairs")

    def show_all_tables(self):
        """Display all tables in the database"""
        with self.conn:
            cursor = self.conn.cursor()
            
            print("\n=== INVOICES TABLE ===")
            cursor.execute('SELECT * FROM invoices')
            self._print_table(cursor)
            
            print("\n=== PURCHASE ORDERS TABLE ===")
            cursor.execute('SELECT * FROM purchase_orders')
            self._print_table(cursor)
            
            print("\n=== VALIDATION RESULTS TABLE ===")
            cursor.execute('SELECT * FROM validation_results')
            self._print_table(cursor)

    def _print_table(self, cursor):
        """Helper to print SQLite table results"""
        # Get column names
        columns = [desc[0] for desc in cursor.description]
        print(" | ".join(columns))
        
        # Get all rows
        rows = cursor.fetchall()
        for row in rows:
            print(" | ".join(str(item) for item in row))

    def close(self):
        """Close database connection"""
        self.conn.close()

def main():
    db_manager = DatabaseManager()
    
    try:
        # Run validation process
        db_manager.run_validation(clear_first=True)
        
        # Show all tables
        db_manager.show_all_tables()
        
    finally:
        db_manager.close()

if __name__ == '__main__':
    main()
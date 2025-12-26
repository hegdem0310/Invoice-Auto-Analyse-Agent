# agents.py (modified)
from crewai import Agent
import os
import shutil
from pathlib import Path

class OrganiseAgent(Agent):
    """Agent to extract structured data from invoice text with focus on primary keys"""
    def __init__(self):
        super().__init__(
            role="Invoice Extraction Specialist",
            goal="Extract primary keys (Invoice ID, PO ID, Order ID) and Total Amount from invoices with consistent naming.",
            backstory="You are an expert AI designed to analyze invoices and extract key fields with semantic understanding."
        )

    def run(self, invoice_text):
        return self.organise_invoice_details(invoice_text)

    def organise_invoice_details(self, text):
        import re
        details = {}
        lines = text.split("\n")

        # Normalization patterns for primary keys
        invoice_patterns = ["invoice number", "invoice no", "invoice id", "invoice #"]
        po_patterns = ["po number", "po no", "po id", "po #", "purchase order", "purchase order number"]
        order_patterns = ["order number", "order no", "order id", "order #"]
        total_patterns = ["total amount", "amount payable", "grand total", "total payable", "final amount"]

        for line in lines:
            line_lower = line.lower()

            # Extract Invoice ID
            if any(pattern in line_lower for pattern in invoice_patterns):
                details["Invoice ID"] = line.split(":")[-1].strip()
            
            # Extract PO ID
            elif any(pattern in line_lower for pattern in po_patterns):
                details["PO ID"] = line.split(":")[-1].strip()
            
            # Extract Order ID
            elif any(pattern in line_lower for pattern in order_patterns):
                details["Order ID"] = line.split(":")[-1].strip()
            
            # Extract Total Amount
            # elif any(pattern in line_lower for pattern in total_patterns):
            #     amount_str = line.split(":")[-1].strip()
            #     # Clean currency symbols and commas
            #     amount_str = re.sub(r"[^\d.]", "", amount_str)
            #     if amount_str:  # Only add if we found a valid number
            #         details["Total Amount"] = float(amount_str)

            elif any(pattern in line_lower for pattern in total_patterns):
                amount_str = line.split(":")[-1].strip()
                if amount_str:  # Only add if we found a valid string
                    details["Total Amount"] = amount_str
        return details

class ValidationAgent(Agent):
    """Agent to validate invoice-PO pairs and organize files"""
    # Define the directory fields as class variables
    invoice_dir: str = "invoices"
    po_dir: str = "purchase_orders"
    po_invoice_dir: str = "PO-Invoice"
    
    def __init__(self):
        super().__init__(
            role="PO-Invoice Validation Specialist",
            goal="Validate invoice-PO pairs by matching primary keys and amounts, then organize matching files",
            backstory="You specialize in verifying invoice-PO relationships and organizing document management systems."
        )
        
        # Create directories if they don't exist
        os.makedirs(self.po_invoice_dir, exist_ok=True)
        os.makedirs(self.invoice_dir, exist_ok=True)
        os.makedirs(self.po_dir, exist_ok=True)

    def run(self, po_data, invoice_data):
        """Validate if invoice belongs to PO and organize files"""
        # First check if we have a matching primary key
        common_key, common_value = self.find_common_primary_key(po_data, invoice_data)
        
        if not common_key:
            return {
                'valid': False,
                'message': "No matching primary key found between PO and Invoice",
                'common_key': None,
                'common_value': None
            }
        
        # Then check if amounts match (if both have amount)
        amount_valid = True
        if 'Total Amount' in po_data and 'Total Amount' in invoice_data:
            amount_valid = abs(float(po_data['Total Amount']) - float(invoice_data['Total Amount'])) < 0.01
        
        # Organize files if we have a match
        if common_key and amount_valid:
            self.organize_matched_files(common_value, po_data, invoice_data)
        
        return {
            'valid': amount_valid,
            'message': "Validation successful" if amount_valid else "Amount mismatch",
            'common_key': common_key,
            'common_value': common_value,
            'amount_match': amount_valid
        }

    def find_common_primary_key(self, po_data, invoice_data):
        """Find which primary key matches between PO and Invoice"""
        # Define possible primary key variants and their semantic equivalents
        key_relationships = {
            'PO ID': ['PO ID', 'Purchase Order ID', 'PO Number', 'PO #'],
            'Order ID': ['Order ID', 'Order Number', 'Order #'],
            'Invoice ID': ['Invoice ID', 'Invoice Number', 'Invoice #']
        }
        
        # Check all possible key relationships
        for po_key, invoice_keys in key_relationships.items():
            if po_key in po_data:
                po_value = po_data[po_key]
                for invoice_key in invoice_keys:
                    if invoice_key in invoice_data and invoice_data[invoice_key] == po_value:
                        return po_key, po_value
        
        # If no direct match, try fuzzy matching of values
        all_po_values = {k:v for k,v in po_data.items() if k in ['PO ID', 'Order ID', 'Invoice ID']}
        all_invoice_values = {k:v for k,v in invoice_data.items() if k in ['PO ID', 'Order ID', 'Invoice ID']}
        
        for po_val in all_po_values.values():
            for inv_val in all_invoice_values.values():
                if po_val == inv_val:
                    # Find which keys these values came from
                    po_key = [k for k,v in po_data.items() if v == po_val][0]
                    inv_key = [k for k,v in invoice_data.items() if v == inv_val][0]
                    return f"{po_key}/{inv_key}", po_val
        
        return None, None

    def organize_matched_files(self, common_value, po_data, invoice_data):
        """Copy matching PO and Invoice files to organized folder structure"""
        # Sanitize folder name
        folder_name = "".join(c for c in common_value if c.isalnum() or c in ('-', '_'))
        pair_folder = os.path.join(self.po_invoice_dir, folder_name)
        os.makedirs(pair_folder, exist_ok=True)
        
        # Debug: Print what we're looking for
        print(f"Creating folder: {pair_folder}")
        
        # Copy PO file (try multiple ID fields)
        po_id = po_data.get('PO ID', '') or po_data.get('Order ID', '') or po_data.get('Purchase Order ID', '')
        if po_id:
            po_files = self.find_files_with_id(self.po_dir, po_id)
            print(f"Looking for PO files with ID '{po_id}' in {self.po_dir}")
            print(f"Found PO files: {po_files}")
            for po_file in po_files:
                dest_path = os.path.join(pair_folder, os.path.basename(po_file))
                shutil.copy2(po_file, dest_path)
                print(f"Copied PO file: {po_file} -> {dest_path}")
        
        # Copy Invoice file (try multiple ID fields)
        invoice_id = invoice_data.get('Invoice ID', '') or invoice_data.get('Invoice Number', '') or invoice_data.get('Invoice #', '')
        if invoice_id:
            invoice_files = self.find_files_with_id(self.invoice_dir, invoice_id)
            print(f"Looking for Invoice files with ID '{invoice_id}' in {self.invoice_dir}")
            print(f"Found Invoice files: {invoice_files}")
            for invoice_file in invoice_files:
                dest_path = os.path.join(pair_folder, os.path.basename(invoice_file))
                shutil.copy2(invoice_file, dest_path)
                print(f"Copied Invoice file: {invoice_file} -> {dest_path}")

    def find_files_with_id(self, directory, id_value):
        """Find files in directory that contain the ID in their filename"""
        if not id_value:
            return []
        
        # Check if directory exists
        if not os.path.exists(directory):
            print(f"Warning: Directory {directory} does not exist")
            return []
            
        matching_files = []
        print(f"Searching in directory: {directory}")
        print(f"Files in directory: {os.listdir(directory) if os.path.exists(directory) else 'Directory not found'}")
        
        for filename in os.listdir(directory):
            filepath = os.path.join(directory, filename)
            if os.path.isfile(filepath):
                # Try exact match first, then partial match
                if (id_value.lower() in filename.lower() or 
                    filename.lower().replace('_', '').replace('-', '').replace(' ', '') in id_value.lower().replace('_', '').replace('-', '').replace(' ', '') or
                    id_value.lower().replace('_', '').replace('-', '').replace(' ', '') in filename.lower().replace('_', '').replace('-', '').replace(' ', '')):
                    matching_files.append(filepath)
                    print(f"Matched file: {filename} with ID: {id_value}")
        
        return matching_files
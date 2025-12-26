import streamlit as st
from dotenv import load_dotenv
import os
import fitz  # PyMuPDF
import google.generativeai as genai
import zipfile
import pandas as pd
import easyocr  # EasyOCR for scanned PDFs
import io
from agents import OrganiseAgent
import re

# Load environment variables
load_dotenv()
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")

# Configure Gemini API
if GOOGLE_API_KEY:
    genai.configure(api_key=GOOGLE_API_KEY)
else:
    st.error("Google API Key not found. Please set it in the .env file.")

# Set Streamlit page configuration
st.set_page_config(page_title="Gemini PDF Invoice Analysis", layout="wide")

reader = easyocr.Reader(["en"])  # Initialize EasyOCR for English

def extract_text_pymupdf(pdf_bytes):
    """Extract text using PyMuPDF. Returns None if no text is found."""
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        extracted_text = "\n".join([page.get_text("text") for page in doc])
        return extracted_text.strip() if extracted_text.strip() else None
    except Exception:
        return None  # If PyMuPDF fails, return None to try OCR

def extract_text_easyocr(pdf_bytes):
    """Extract text using EasyOCR for scanned PDFs."""
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        extracted_text = []
        for page_num in range(len(doc)):
            img = doc[page_num].get_pixmap()
            img_bytes = io.BytesIO(img.tobytes("png"))  # Convert to PNG
            result = reader.readtext(img_bytes.getvalue())  # Perform OCR
            page_text = " ".join([entry[1] for entry in result])  # Extract text
            extracted_text.append(page_text)
        return "\n".join(extracted_text).strip()
    except Exception as e:
        return f"Error processing OCR: {str(e)}"  # Handle OCR failure gracefully

def analyze_invoice(invoice_text):
    """Process invoice text with Gemini AI focusing on primary keys."""
    prompt = f"""
You are an expert in invoice data extraction focusing on primary identifiers and total amount.

Given the following invoice text, extract these key fields with semantic understanding:
- Invoice ID (look for: invoice number, invoice no, invoice id, invoice #)
- PO ID (look for: po number, po no, po id, po #, purchase order, purchase order number)
- Order ID (look for: order number, order no, order id, order #)
- Total Amount (look for: total amount, amount payable, grand total, total payable, final amount)

Return ONLY these fields in the EXACT following key-value format:
Invoice ID: <value>
PO ID: <value>
Order ID: <value>
Total Amount: <value>

CRITICAL RULES FOR TOTAL AMOUNT:
1. PRESERVE ALL DECIMAL POINTS EXACTLY as they appear in the original text
2. PRESERVE CURRENCY SYMBOLS - keep them as they appear
3. If you see $150.00, return exactly: $150.00
4. If you see $4,744.60, return exactly: $4,744.60
5. If you see €15,000.50, return exactly: €15,000.50
6. DO NOT add or remove decimal places
7. DO NOT multiply or divide the number
8. Keep the exact format including currency symbols and commas
9. Keep the exact decimal precision from the source

Other Rules:
1. Use the exact field names above (Invoice ID, PO ID, Order ID, Total Amount)
2. For Total Amount, preserve ALL formatting including currency symbols and commas
3. If a field is not found, omit it completely
4. Do not include any other fields or explanations
5. If multiple values seem to match, choose the most prominent/likely one

Invoice Text:
{invoice_text}
"""

    model = genai.GenerativeModel("gemini-1.5-flash") 
    response = model.generate_content(prompt)
    
    # Post-process the response to fix common decimal issues
    result = response.text.strip()
    result = fix_total_amount(result, invoice_text)
    
    return result

def fix_total_amount(ai_response, original_invoice_text):
    """
    Post-process the AI response to fix total amount extraction issues
    by cross-referencing with the original invoice text.
    """
    # Extract the total amount from AI response
    total_match = re.search(r'Total Amount:\s*([^\n]+)', ai_response)
    if not total_match:
        return ai_response
    
    ai_total = total_match.group(1).strip()
    
    # Find potential total amounts in the original invoice text with currency symbols
    # Look for common total amount patterns preserving full format
    amount_patterns = [
        r'(?:total\s*amount|grand\s*total|amount\s*payable|total\s*payable|final\s*amount)[:\s]*([€$£¥₹][0-9,]+\.?[0-9]*)',
        r'(?:total\s*amount|grand\s*total|amount\s*payable|total\s*payable|final\s*amount)[:\s]*([0-9,]+\.?[0-9]*\s*[€$£¥₹])',
        r'([€$£¥₹][0-9,]+\.[0-9]{2})',  # Standard currency format
        r'(?:total|amount)[:\s]*([€$£¥₹][0-9,]+\.?[0-9]*)',
        r'([€$£¥₹][0-9,]+(?:\.[0-9]+)?)'  # Any currency amount
    ]
    
    found_amounts = []
    for pattern in amount_patterns:
        matches = re.findall(pattern, original_invoice_text, re.IGNORECASE)
        found_amounts.extend(matches)
    
    if not found_amounts:
        return ai_response
    
    # Clean and normalize found amounts for comparison (but preserve original format)
    best_match = None
    ai_digits = re.sub(r'[^0-9.]', '', ai_total)
    
    for amount in found_amounts:
        amount_digits = re.sub(r'[^0-9.]', '', amount)
        # Check if the digits match
        if ai_digits == amount_digits or abs(float(ai_digits or '0') - float(amount_digits or '0')) < 0.01:
            best_match = amount
            break
    
    # If we found a better match, replace it
    if best_match and best_match != ai_total:
        corrected_response = re.sub(
            r'Total Amount:\s*[^\n]+',
            f'Total Amount: {best_match}',
            ai_response
        )
        return corrected_response
    
    return ai_response

# Initialize agents
organise_agent = OrganiseAgent()

# Streamlit UI
st.header("Gemini PDF Invoice Analysis")

uploaded_file = st.file_uploader("Upload an invoice PDF or a ZIP file containing PDFs...", type=["pdf", "zip"])
submit = st.button("Analyze Invoice(s)")

if submit and uploaded_file:
    if uploaded_file.type == "application/pdf":
        pdf_bytes = uploaded_file.read()  # Read the file once and store it in memory
        
        extracted_text = extract_text_pymupdf(io.BytesIO(pdf_bytes))
        
        # If PyMuPDF fails or returns empty text, try EasyOCR
        if not extracted_text:
            extracted_text = extract_text_easyocr(io.BytesIO(pdf_bytes))
        
        tab1, tab2, tab3 = st.tabs(["Extracted Text", "AI Extracted Invoice Data", "Validation Report"])
        
        with tab1:
            st.subheader("Extracted Text:")
            st.write(extracted_text)
        
        structured_invoice = analyze_invoice(extracted_text)
        
        with tab2:
            st.subheader("AI Extracted Invoice Data:")
            st.write(structured_invoice)
        
        extracted_data = organise_agent.run(structured_invoice)

        
        with tab3:
            st.subheader("Organized Data:")
            st.write(extracted_data)
    
    elif uploaded_file.name.endswith(".zip"):
        all_invoice_data = []
        with zipfile.ZipFile(uploaded_file, "r") as zip_ref:
            for file_name in zip_ref.namelist():
                if file_name.endswith(".pdf"):
                    with zip_ref.open(file_name) as pdf_file:
                        pdf_bytes = pdf_file.read()
                        extracted_text = extract_text_pymupdf(io.BytesIO(pdf_bytes))
                        if not extracted_text:
                            extracted_text = extract_text_easyocr(io.BytesIO(pdf_bytes))
                        structured_invoice = analyze_invoice(extracted_text)
                        extracted_data = organise_agent.run(structured_invoice)
                        all_invoice_data.append(extracted_data)
        
        if all_invoice_data:
            df = pd.DataFrame(all_invoice_data)
            st.subheader("Extracted Invoice Data (CSV):")
            st.write(df)
            csv = df.to_csv(index=False).encode("utf-8")
            st.download_button("Download CSV", data=csv, file_name="extracted_invoices.csv", mime="text/csv")
        else:
            st.warning("No valid invoice data found in the ZIP file.")
    else:
        st.error("Unsupported file type. Please upload a PDF or ZIP file.")

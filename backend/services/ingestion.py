"""
Document Ingestion Service
Handles PDF processing and vector database ingestion for RAG pipeline.
"""

import os
import logging
from typing import Dict, Any, List
from pathlib import Path
from dotenv import load_dotenv

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

try:
    from langchain_community.document_loaders import PyPDFLoader
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from langchain_openai import OpenAIEmbeddings
    from pinecone import Pinecone
    _INGESTION_DEPS_AVAILABLE = True
    _INGESTION_IMPORT_ERROR = None
except ImportError as _err:
    PyPDFLoader = None
    RecursiveCharacterTextSplitter = None
    OpenAIEmbeddings = None
    Pinecone = None
    _INGESTION_DEPS_AVAILABLE = False
    _INGESTION_IMPORT_ERROR = str(_err)


def extract_and_chunk_pdf(
    file_path: str,
    chunk_size: int = 1000,
    chunk_overlap: int = 200
) -> Dict[str, Any]:
    """
    Extract text from a PDF file using PyPDFLoader and split into chunks using
    RecursiveCharacterTextSplitter.
    Operates locally and does not require cloud AI credentials (OpenAI/Pinecone).
    
    Args:
        file_path: Path to the PDF file
        chunk_size: Maximum characters per chunk (default: 1000)
        chunk_overlap: Overlap between consecutive chunks (default: 200)
        
    Returns:
        Dictionary with extraction status, pages, chunks, and metadata
    """
    if not _INGESTION_DEPS_AVAILABLE:
        error_msg = f"Document ingestion dependencies not installed: {_INGESTION_IMPORT_ERROR}. Please install backend/requirements.txt."
        logger.warning(error_msg)
        return {"success": False, "error": error_msg, "error_type": "missing_dependencies"}

    if not os.path.exists(file_path):
        error_msg = f"File not found: {file_path}"
        logger.error(error_msg)
        return {"success": False, "error": error_msg, "error_type": "file_not_found"}

    filename = Path(file_path).name
    try:
        logger.info(f"Loading PDF document: {file_path}")
        loader = PyPDFLoader(file_path)
        documents = loader.load()

        if not documents:
            error_msg = f"No content extracted from PDF: {filename}"
            logger.warning(error_msg)
            return {
                "success": False,
                "error": error_msg,
                "error_type": "empty_document",
                "pages": 0,
                "chunks": [],
                "chunks_count": 0,
                "filename": filename
            }

        # Step 2: Split text into chunks
        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            length_function=len,
        )
        raw_chunks = text_splitter.split_documents(documents)

        # Check if chunks contain actual non-whitespace text
        valid_chunks = [c for c in raw_chunks if c.page_content and len(c.page_content.strip()) > 0]

        if not valid_chunks:
            error_msg = f"No text content could be extracted from {filename} (document may be image-only, scanned without OCR, or empty)."
            logger.warning(error_msg)
            return {
                "success": False,
                "error": error_msg,
                "error_type": "no_text_content",
                "pages": len(documents),
                "chunks": [],
                "chunks_count": 0,
                "filename": filename
            }

        chunks_data = []
        for i, chunk in enumerate(valid_chunks):
            chunk_id = f"{filename}_{i}"
            chunks_data.append({
                "id": chunk_id,
                "source": filename,
                "text": chunk.page_content,
                "page": chunk.metadata.get("page", 0),
                "chunk_index": i,
                "metadata": chunk.metadata
            })

        logger.info(f"Successfully extracted {len(documents)} pages and created {len(chunks_data)} text chunks for {filename}")
        return {
            "success": True,
            "pages": len(documents),
            "chunks_count": len(chunks_data),
            "chunks": chunks_data,
            "filename": filename,
            "documents": documents
        }
    except Exception as e:
        error_msg = f"PDF text extraction failed: {str(e)}"
        logger.error(error_msg, exc_info=True)
        return {
            "success": False,
            "error": error_msg,
            "error_type": "extraction_error",
            "filename": filename
        }


def process_pdf(file_path: str) -> Dict[str, Any]:
    """
    Process a PDF file and ingest it into Pinecone vector database.
    Performs local extraction and chunking first, then proceeds to vector embedding
    and Pinecone indexing if cloud credentials are configured.

    Args:
        file_path: Path to the PDF file to process
        
    Returns:
        Dictionary with processing status and details
    """
    if not _INGESTION_DEPS_AVAILABLE:
        error_msg = f"Document ingestion dependencies not installed: {_INGESTION_IMPORT_ERROR}. Please install backend/requirements.txt."
        logger.warning(error_msg)
        return {"success": False, "error": error_msg}

    # Step 1 & 2: Local extraction and chunking
    extraction = extract_and_chunk_pdf(file_path)
    if not extraction.get("success"):
        return extraction

    filename = extraction.get("filename", Path(file_path).name)
    chunks_data = extraction.get("chunks", [])

    # Step 3: Check OpenAI API credentials
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key or not (openai_key.startswith("sk-") or openai_key.startswith("sk-proj-")):
        error_msg = "OpenAI credentials not configured in environment variables"
        logger.warning(error_msg)
        return {
            "success": False,
            "error": error_msg,
            "error_type": "missing_openai_credentials",
            "pages": extraction.get("pages", 0),
            "chunks_count": len(chunks_data),
            "filename": filename
        }

    # Step 4: Check Pinecone credentials
    pinecone_api_key = os.getenv("PINECONE_API_KEY")
    pinecone_index_name = os.getenv("PINECONE_INDEX_NAME")
    if not pinecone_api_key or not pinecone_index_name:
        error_msg = "Pinecone credentials not found in environment variables"
        logger.error(error_msg)
        return {
            "success": False,
            "error": error_msg,
            "error_type": "missing_pinecone_credentials",
            "pages": extraction.get("pages", 0),
            "chunks_count": len(chunks_data),
            "filename": filename
        }

    try:
        # Initialize OpenAI Embeddings (matching Pinecone index: 1024 dimensions)
        logger.info("Initializing embeddings...")
        embeddings = OpenAIEmbeddings(
            model="text-embedding-3-large",
            dimensions=1024,
            openai_api_key=openai_key
        )

        logger.info("Connecting to Pinecone...")
        pc = Pinecone(api_key=pinecone_api_key)
        pinecone_host = os.getenv("PINECONE_HOST")
        if pinecone_host:
            index = pc.Index(name=pinecone_index_name, host=pinecone_host)
        else:
            index = pc.Index(pinecone_index_name)

        # Step 5: Process and upsert chunks
        logger.info("Generating embeddings and upserting to Pinecone...")
        vectors_to_upsert = []

        for i, chunk_item in enumerate(chunks_data):
            chunk_id = chunk_item["id"]
            embedding = embeddings.embed_query(chunk_item["text"])
            metadata = {
                "source": filename,
                "text": chunk_item["text"],
                "page": chunk_item.get("page", 0),
                "chunk_index": i
            }
            vectors_to_upsert.append({
                "id": chunk_id,
                "values": embedding,
                "metadata": metadata
            })

            if len(vectors_to_upsert) >= 100:
                index.upsert(vectors=vectors_to_upsert)
                logger.info(f"Upserted batch of {len(vectors_to_upsert)} vectors")
                vectors_to_upsert = []

        if vectors_to_upsert:
            index.upsert(vectors=vectors_to_upsert)
            logger.info(f"Upserted final batch of {len(vectors_to_upsert)} vectors")

        success_msg = f"Successfully processed {len(chunks_data)} chunks from {filename}"
        logger.info(success_msg)

        return {
            "success": True,
            "message": success_msg,
            "chunks_processed": len(chunks_data),
            "chunks_count": len(chunks_data),
            "filename": filename
        }

    except Exception as e:
        error_msg = f"PDF processing failed: {str(e)}"
        logger.error(error_msg, exc_info=True)
        return {
            "success": False,
            "error": error_msg,
            "error_type": "processing_error",
            "chunks_count": len(chunks_data),
            "filename": filename
        }


def get_ingestion_stats() -> Dict[str, Any]:
    """
    Get statistics about documents in Pinecone index.
    
    Returns:
        Dictionary with index statistics
    """
    try:
        pinecone_api_key = os.getenv("PINECONE_API_KEY")
        pinecone_index_name = os.getenv("PINECONE_INDEX_NAME")
        
        if not pinecone_api_key or not pinecone_index_name:
            return {"error": "Pinecone credentials not configured"}
        
        pc = Pinecone(api_key=pinecone_api_key)
        index = pc.Index(pinecone_index_name)
        
        stats = index.describe_index_stats()
        
        return {
            "success": True,
            "total_vectors": stats.get("total_vector_count", 0),
            "dimension": stats.get("dimension", 0),
            "index_fullness": stats.get("index_fullness", 0)
        }
        
    except Exception as e:
        logger.error(f"Failed to get index stats: {str(e)}")
        return {"success": False, "error": str(e)}

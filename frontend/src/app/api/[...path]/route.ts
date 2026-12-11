import { NextRequest } from "next/server";
import { forwardToBackend } from "@/lib/gateway";

export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ path: string[] }> }
) {
  const resolvedParams = await params;
  const relativePath = (resolvedParams.path || []).join("/");
  return forwardToBackend(req, relativePath);
}

export async function POST(
  req: NextRequest,
  { params }: { params: Promise<{ path: string[] }> }
) {
  const resolvedParams = await params;
  const relativePath = (resolvedParams.path || []).join("/");
  return forwardToBackend(req, relativePath);
}

export async function DELETE(
  req: NextRequest,
  { params }: { params: Promise<{ path: string[] }> }
) {
  const resolvedParams = await params;
  const relativePath = (resolvedParams.path || []).join("/");
  return forwardToBackend(req, relativePath);
}

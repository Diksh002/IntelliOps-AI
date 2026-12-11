import { NextRequest } from "next/server";
import { forwardToBackend } from "@/lib/gateway";

export async function POST(req: NextRequest) {
  return forwardToBackend(req, "chat");
}

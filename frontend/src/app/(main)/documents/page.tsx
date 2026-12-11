"use client";

import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Upload, Search, Filter, Grid, List, FileText, CheckCircle, Clock, AlertCircle } from "lucide-react";
import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { fetchDocuments, uploadDocument } from "@/lib/api";
import { toast } from "sonner";

interface DocumentItem {
    id: string | number;
    name: string;
    status: string;
    size?: string;
    upload_date?: string;
}

export default function DocumentsPage() {
    const [viewMode, setViewMode] = useState<"grid" | "list">("grid");
    const [searchQuery, setSearchQuery] = useState("");
    const [statusFilter, setStatusFilter] = useState<string>("all");
    const queryClient = useQueryClient();

    const { data: documents, isLoading } = useQuery<DocumentItem[]>({
        queryKey: ['documents'],
        queryFn: fetchDocuments,
        refetchInterval: 5000
    });

    const uploadMutation = useMutation({
        mutationFn: uploadDocument,
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['documents'] });
            toast.success("Document uploaded and queued for processing");
        },
        onError: (err: Error) => {
            toast.error(err.message || "Failed to upload document");
        }
    });

    const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
        const file = e.target.files?.[0];
        if (!file) return;

        if (!file.name.toLowerCase().endsWith(".pdf")) {
            toast.error("Invalid file format. Only PDF documents are supported.");
            e.target.value = "";
            return;
        }

        const maxBytes = 10 * 1024 * 1024;
        if (file.size > maxBytes) {
            toast.error("File size exceeds the 10MB limit.");
            e.target.value = "";
            return;
        }

        uploadMutation.mutate(file);
        e.target.value = "";
    };

    const getStatusIcon = (status: string) => {
        switch (status) {
            case "processed":
                return <CheckCircle className="h-4 w-4 text-green-500" />;
            case "processing":
                return <Clock className="h-4 w-4 text-yellow-500 animate-spin" />;
            case "failed":
                return <AlertCircle className="h-4 w-4 text-red-500" />;
            default:
                return <Clock className="h-4 w-4 text-gray-500" />;
        }
    };

    const filteredDocuments = documents?.filter((doc: DocumentItem) => {
        const matchesSearch = doc.name.toLowerCase().includes(searchQuery.toLowerCase());
        const matchesStatus = statusFilter === "all" || doc.status.toLowerCase() === statusFilter.toLowerCase();
        return matchesSearch && matchesStatus;
    }) || [];

    return (
        <div className="p-8 space-y-8">
            {/* Header */}
            <div className="flex items-center justify-between">
                <div>
                    <h1 className="text-3xl font-bold">Document Intelligence Hub</h1>
                    <p className="text-muted-foreground">Manage and process your enterprise documents</p>
                </div>
                <div className="flex flex-col items-end">
                    <div className="relative">
                        <input
                            type="file"
                            className="absolute inset-0 opacity-0 cursor-pointer"
                            onChange={handleFileUpload}
                            accept=".pdf"
                            disabled={uploadMutation.isPending}
                        />
                        <Button className="gap-2" disabled={uploadMutation.isPending}>
                            <Upload className="h-4 w-4" />
                            {uploadMutation.isPending ? "Uploading..." : "Upload Documents"}
                        </Button>
                    </div>
                    <span className="text-[11px] text-muted-foreground mt-1">Supported format: PDF (up to 10MB)</span>
                </div>
            </div>

            {/* Search and Filters */}
            <Card className="p-4 bg-card/50 backdrop-blur-sm border-border/40">
                <div className="flex flex-wrap gap-4 items-center">
                    <div className="flex-1 min-w-[300px]">
                        <div className="relative">
                            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                            <Input
                                placeholder="Search documents by name..."
                                className="pl-10"
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                            />
                        </div>
                    </div>
                    <div className="flex items-center gap-2">
                        <Filter className="h-4 w-4 text-muted-foreground" />
                        <select
                            value={statusFilter}
                            onChange={(e) => setStatusFilter(e.target.value)}
                            className="bg-card border border-border/40 rounded-md px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                        >
                            <option value="all">All Statuses</option>
                            <option value="processed">Processed</option>
                            <option value="processing">Processing</option>
                            <option value="failed">Failed</option>
                        </select>
                    </div>
                    <div className="flex gap-2">
                        <Button
                            variant={viewMode === "grid" ? "default" : "outline"}
                            size="icon"
                            onClick={() => setViewMode("grid")}
                        >
                            <Grid className="h-4 w-4" />
                        </Button>
                        <Button
                            variant={viewMode === "list" ? "default" : "outline"}
                            size="icon"
                            onClick={() => setViewMode("list")}
                        >
                            <List className="h-4 w-4" />
                        </Button>
                    </div>
                </div>
            </Card>

            {/* Documents List / Grid */}
            {isLoading ? (
                <div className="p-12 text-center text-muted-foreground">
                    <Clock className="h-8 w-8 animate-spin mx-auto mb-2 text-purple-400" />
                    Loading enterprise documents...
                </div>
            ) : filteredDocuments.length === 0 ? (
                <Card className="p-12 text-center border-dashed border-border/40 bg-card/20">
                    <FileText className="h-10 w-10 text-muted-foreground mx-auto mb-3 opacity-50" />
                    <p className="font-semibold text-lg">No documents found</p>
                    <p className="text-sm text-muted-foreground mt-1 max-w-md mx-auto">
                        {searchQuery || statusFilter !== "all"
                            ? "No documents match your active search and filter criteria. Try resetting filters."
                            : "No enterprise documents have been uploaded yet. Upload a PDF to begin indexing and semantic search."}
                    </p>
                </Card>
            ) : viewMode === "grid" ? (
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {filteredDocuments.map((doc: DocumentItem) => (
                        <Card key={doc.id} className="p-4 bg-card/50 backdrop-blur-sm border-border/40 hover:border-primary/50 transition-colors">
                            <div className="flex items-start gap-3">
                                <div className="h-12 w-12 rounded-lg bg-blue-500/10 flex items-center justify-center flex-shrink-0">
                                    <FileText className="h-6 w-6 text-blue-500" />
                                </div>
                                <div className="flex-1 min-w-0">
                                    <p className="font-medium truncate" title={doc.name}>{doc.name}</p>
                                    <div className="flex items-center gap-2 mt-1">
                                        {getStatusIcon(doc.status)}
                                        <span className="text-xs text-muted-foreground capitalize">{doc.status}</span>
                                    </div>
                                </div>
                            </div>
                            <div className="mt-4 pt-4 border-t border-border/20 flex items-center justify-between text-xs text-muted-foreground">
                                <span>{doc.size || "Unknown size"}</span>
                                <span>{doc.upload_date || "Recent"}</span>
                            </div>
                        </Card>
                    ))}
                </div>
            ) : (
                <Card className="p-4 bg-card/50 backdrop-blur-sm border-border/40">
                    <div className="space-y-2">
                        {filteredDocuments.map((doc: DocumentItem) => (
                            <div key={doc.id} className="flex items-center gap-4 p-3 rounded-lg hover:bg-secondary/50">
                                <FileText className="h-5 w-5 text-blue-500" />
                                <div className="flex-1 min-w-0">
                                    <p className="font-medium truncate" title={doc.name}>{doc.name}</p>
                                </div>
                                <div className="flex items-center gap-2">
                                    {getStatusIcon(doc.status)}
                                    <span className="text-xs text-muted-foreground capitalize w-20">{doc.status}</span>
                                </div>
                                <span className="text-xs text-muted-foreground w-20">{doc.size || "Unknown"}</span>
                                <span className="text-xs text-muted-foreground w-28">{doc.upload_date || "Recent"}</span>
                            </div>
                        ))}
                    </div>
                </Card>
            )}
        </div>
    );
}

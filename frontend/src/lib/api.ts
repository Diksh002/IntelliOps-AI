const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

async function handleResponse<T>(res: Response, fallbackMessage: string): Promise<T> {
    if (!res.ok) {
        let errorDetail = fallbackMessage;
        try {
            const data = await res.json();
            errorDetail = data.detail || data.error || fallbackMessage;
        } catch {
            // response was not JSON or empty
        }
        throw new Error(errorDetail);
    }
    return res.json();
}

export interface DashboardStats {
    revenue: string;
    revenue_raw?: number;
    documents: number;
    queries: number;
    agents_active: number;
}

export interface DocumentItem {
    id: string | number;
    name: string;
    status: string;
    size?: string;
    upload_date?: string;
}

export interface ActivityItem {
    id?: number;
    agent_name: string;
    query: string;
    duration_ms?: number;
    status?: string;
    timestamp?: string;
}

export interface CustomAgentItem {
    id: number;
    name: string;
    description: string;
    system_prompt: string;
    tools: string[];
    created_at?: string;
}

export interface AgentExecutionResult {
    success: boolean;
    agent_name: string;
    response: string;
    error?: string;
    duration_ms?: number;
}

export async function fetchStats(): Promise<DashboardStats> {
    const res = await fetch(`${API_URL}/api/stats`);
    return handleResponse<DashboardStats>(res, "Failed to fetch stats");
}

export async function fetchDocuments(): Promise<DocumentItem[]> {
    const res = await fetch(`${API_URL}/api/documents`);
    return handleResponse<DocumentItem[]>(res, "Failed to fetch documents");
}

export async function uploadDocument(file: File): Promise<{ success: boolean; message: string; document_id?: number }> {
    const formData = new FormData();
    formData.append("file", file);

    const res = await fetch(`${API_URL}/api/documents/upload`, {
        method: "POST",
        body: formData,
    });

    return handleResponse<{ success: boolean; message: string; document_id?: number }>(res, "Failed to upload document");
}

export async function fetchAgentActivity(): Promise<ActivityItem[]> {
    const res = await fetch(`${API_URL}/api/agents/activity`);
    return handleResponse<ActivityItem[]>(res, "Failed to fetch agent activity");
}

export async function executeAgent(agentType: string, query: string): Promise<AgentExecutionResult> {
    const res = await fetch(`${API_URL}/api/agents/execute`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ agent_type: agentType, query }),
    });

    return handleResponse<AgentExecutionResult>(res, "Failed to execute agent");
}

export async function createCustomAgent(agent: {
    name: string;
    description: string;
    system_prompt: string;
    tools: string[];
}): Promise<{ success: boolean; agent_id: number; message: string }> {
    const res = await fetch(`${API_URL}/api/agents/custom`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify(agent),
    });

    return handleResponse<{ success: boolean; agent_id: number; message: string }>(res, "Failed to create custom agent");
}

export async function fetchCustomAgents(): Promise<CustomAgentItem[]> {
    const res = await fetch(`${API_URL}/api/agents/custom`);
    return handleResponse<CustomAgentItem[]>(res, "Failed to fetch custom agents");
}

export async function deleteCustomAgent(agentId: number): Promise<{ success: boolean; message: string }> {
    const res = await fetch(`${API_URL}/api/agents/custom/${agentId}`, {
        method: "DELETE",
    });

    return handleResponse<{ success: boolean; message: string }>(res, "Failed to delete custom agent");
}

// ========== ANALYTICS API ==========

export interface AnalyticsSummary {
    total_queries: number;
    avg_latency_ms: number;
    recent_queries_24h: number;
    success_rate: number;
    queries_by_agent: Array<{ agent: string; count: number }>;
    revenue_trends?: Array<{ month: string; revenue: number }>;
    hourly_queries?: Array<{ hour: string; queries: number }>;
}

export async function fetchAnalyticsSummary(): Promise<AnalyticsSummary> {
    const res = await fetch(`${API_URL}/api/analytics/summary`);
    return handleResponse<AnalyticsSummary>(res, "Failed to fetch analytics");
}

// ========== SETTINGS API ==========

export interface UserSettings {
    openai_model: string;
    theme: string;
    notifications: string;
    auto_save: string;
}

export async function fetchSettings(): Promise<UserSettings> {
    const res = await fetch(`${API_URL}/api/settings`);
    return handleResponse<UserSettings>(res, "Failed to fetch settings");
}

export async function saveSettings(settings: Partial<UserSettings>): Promise<{ success: boolean; message: string }> {
    const res = await fetch(`${API_URL}/api/settings`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ settings }),
    });

    return handleResponse<{ success: boolean; message: string }>(res, "Failed to save settings");
}

// ========== HISTORY API ==========

export interface QueryHistoryItem {
    id: number;
    query: string;
    result: string;
    timestamp: string;
}

export async function fetchQueryHistory(): Promise<QueryHistoryItem[]> {
    const res = await fetch(`${API_URL}/api/history`);
    return handleResponse<QueryHistoryItem[]>(res, "Failed to fetch history");
}

// ========== CHAT API ==========

export interface ChatResponse {
    response: string;
    thoughts: string[];
    data?: Record<string, unknown>;
    visual_artifact?: string;
}

export async function sendChatMessage(message: string): Promise<ChatResponse> {
    const res = await fetch(`${API_URL}/chat`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ message }),
    });

    return handleResponse<ChatResponse>(res, "Failed to send message");
}

import { apiClient } from "./apiClient";
import type { AssistantChatResponse, Conversation } from "@/types/api";

export const assistantService = {
  chat(message: string, language: "en" | "hi" = "en") {
    return apiClient.post<AssistantChatResponse>("/assistant/chat", {
      message,
      language,
    });
  },
  conversations() {
    return apiClient.get<Pick<Conversation, "id" | "title" | "createdAt">[]>(
      "/assistant/conversations",
    );
  },
  conversation(id: string) {
    return apiClient.get<Conversation>(`/assistant/conversations/${id}`);
  },
};

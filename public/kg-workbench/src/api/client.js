export const API_BASE = window.__API_BASE__ || '';

async function readStages(response, onStage) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  // A large final result can span many network chunks. Split only new data.
  const parts = [];
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error('连接已中断，未收到处理结果，请先核对图谱版本。');
      const lines = value.split('\n');
      const tail = lines.pop();
      for (const line of lines) {
        parts.push(line);
        const text = parts.join('');
        parts.length = 0;
        if (!text) continue;
        const message = JSON.parse(text);
        if (message.stage) {
          onStage(message.stage, message);
        } else if (message.status >= 200 && message.status < 300) {
          return message.result;
        } else {
          throw new Error(message.result?.error || message.result?.message || '处理失败。');
        }
      }
      if (tail) parts.push(tail);
    }
  } finally {
    reader.releaseLock();
  }
}

export async function requestJson(path, { onStage, ...options } = {}) {
  const isFormData = options.body instanceof FormData;
  const headers = isFormData ? (options.headers || {}) : {
    'Content-Type': 'application/json',
    ...(options.headers || {}),
  };
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: onStage ? { ...headers, Accept: 'application/x-ndjson' } : headers,
  });

  if (!response.ok) {
    let message = `Request failed: ${response.status}`;
    try {
      const data = await response.json();
      message = data?.error || data?.message || message;
    } catch {
      message = `请求失败（HTTP ${response.status}），服务未返回可识别的错误信息。`;
    }
    throw new Error(message);
  }

  if (onStage && response.headers.get('Content-Type')?.includes('application/x-ndjson')) {
    return readStages(response, onStage);
  }
  return response.json();
}

export async function api(action, query = {}, payload) {
  const search = new URLSearchParams(query);
  const options = payload === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  };
  const response = await fetch(`/afterring/v1/${action}?${search}`, options);
  const data = await response.json();
  if (!response.ok) {
    const details = data.missing?.map(([a,b]) => `[${a}, ${b})`).join("、");
    throw new Error(details ? `${data.message} ${details}` : data.message);
  }
  return data;
}

export function download(name, value) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], {type: "application/json"}));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

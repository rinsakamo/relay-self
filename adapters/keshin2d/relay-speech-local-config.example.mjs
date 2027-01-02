// Owner installs this exact local configuration outside the Relay repo.
// Replace createProvider with a trusted local PCM synthesizer integration.
// This default deliberately refuses to speak instead of using a wrong clip.
export const config={parentOrigin:"http://127.0.0.1:8765",model:"relm_preview_v2",muted:true};
export function createProvider(){return async()=>{throw Error("PCM provider not configured");};}

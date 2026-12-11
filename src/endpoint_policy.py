def allowed_target(host,port):
 # Voice endpoints choose their own TCP port. Scope remains restricted to
 # official media hosts; the resolver still rejects non-public addresses.
 if not isinstance(host,str) or not isinstance(port,int) or isinstance(port,bool) or not 1<=port<=65535:return False
 h=host.lower().rstrip('.')
 if not h or len(h)>253 or not h.isascii():return False
 labels=h.split('.')
 if any(not label or len(label)>63 or label[0]=='-' or label[-1]=='-' or not all(c.isalnum() or c=='-' for c in label) for label in labels):return False
 if h.endswith('.discord.media'):
  return port==443 or 1024<=port<=65535
 return port==443 and any(h==d or h.endswith('.'+d) for d in ('discord.com','discord.gg','discordapp.com','discordapp.net','discordsays.com','hcaptcha.com'))

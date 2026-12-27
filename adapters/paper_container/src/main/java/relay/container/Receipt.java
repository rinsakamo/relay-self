package relay.container;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.UUID;

/** One bounded versioned server receipt. No client-provided source cell or writes. */
final class Receipt {
    static final int CHEST=1, TABLE=2, MERCHANT=3, FURNACE=4;
    record Source(int kind, String level, int x, int y, int z, int entity, UUID uuid) {
        static Source block(int kind, String level, int x, int y, int z) {
            return new Source(kind, level, x, y, z, 0, null);
        }
        static Source merchant(String level, int id, UUID uuid) {
            return new Source(MERCHANT, level, 0, 0, 0, id, uuid);
        }
    }
    record Item(int id, int count, boolean plain) {
        boolean valid() {
            return count==0 ? id==-1 && plain : count>0 && count<=99 && id>=0;
        }
    }
    record Quote(int index, Item costA, Item costB, Item result, int uses, boolean stopped) {
        boolean valid() { return index>=0 && costA.valid() && costA.count()>0 && costB.valid()
            && result.valid() && result.count()>0 && uses>=0; }
    }
    static int slots(int kind) {
        return switch (kind) { case CHEST -> 63; case TABLE -> 46; case MERCHANT, FURNACE -> 39; default -> 0; };
    }
    static byte[] encode(int ticket, int actor, UUID identity, int menu, long generation,
                         int state, Source source, boolean cursorEmpty, List<Item> slots, int totalQuotes, List<Quote> quotes) {
        return encodeBody(ticket,actor,identity,menu,generation,state,source,cursorEmpty,null,slots,totalQuotes,quotes,null);
    }
    static byte[] encodeExtended(int ticket,int actor,UUID identity,int menu,long generation,
                         int state,Source source,Item cursor,List<Item> slots,int totalQuotes,List<Quote> quotes) {
        if(cursor==null || !cursor.valid()) throw new IllegalArgumentException();
        return encodeBody(ticket,actor,identity,menu,generation,state,source,cursor.count()==0,cursor,slots,totalQuotes,quotes,null);
    }
    static byte[] encodeExtended(int ticket,int actor,UUID identity,int menu,long generation,
                         int state,Source source,Item cursor,List<Item> slots,int totalQuotes,List<Quote> quotes,byte[] roles) {
        if(cursor==null || !cursor.valid()) throw new IllegalArgumentException();
        return encodeBody(ticket,actor,identity,menu,generation,state,source,cursor.count()==0,cursor,slots,totalQuotes,quotes,roles);
    }
    private static byte[] encodeBody(int ticket,int actor,UUID identity,int menu,long generation,
                         int state,Source source,boolean cursorEmpty,Item cursor,List<Item> slots,int totalQuotes,List<Quote> quotes,byte[] roles) {
        if (ticket==0 || actor<=0 || identity==null || menu<=0 || menu>255 || generation<=0
                || state<0 || state>32767 || source==null || source.level()==null
                || !source.level().matches("[a-z0-9_.-]+:[a-z0-9_./-]+")
                || source.level().length()>128 || slots.size()!=slots(source.kind())
                || slots.stream().anyMatch(i -> !i.valid())) throw new IllegalArgumentException();
        boolean merchant=source.kind()==MERCHANT;
        boolean furnace=source.kind()==FURNACE;
        if(furnace ? cursor==null || roles==null || roles.length!=36*9 : roles!=null) throw new IllegalArgumentException();
        if(furnace) {
            var proof=ByteBuffer.wrap(roles);
            for(int i=0;i<36;i++){
                int bits=proof.get(),id=proof.getInt(),count=proof.getInt();
                if(bits<0||bits>3||slots.get(i+3).count()==0&&bits!=0
                        ||((bits&1)!=0?id<0||count<1||count>64:id!=-1||count!=0))
                    throw new IllegalArgumentException();
            }
        }
        if (totalQuotes<0 || totalQuotes>255 || quotes.size()!=Math.min(totalQuotes,16) ||
                !merchant&&totalQuotes>0 || quotes.stream().anyMatch(q->!q.valid())) throw new IllegalArgumentException();
        for(int i=0;i<quotes.size();i++) if(quotes.get(i).index()!=i) throw new IllegalArgumentException();
        if (merchant ? source.entity()<=0 || source.uuid()==null :
                source.entity()!=0 || source.uuid()!=null || Math.abs((long)source.x())>29_999_984
                || Math.abs((long)source.z())>29_999_984 || Math.abs((long)source.y())>2048)
            throw new IllegalArgumentException();
        byte[] level=source.level().getBytes(StandardCharsets.US_ASCII);
        // version, ticket, actor id+UUID, menu, generation, state, kind, level,
        // target cell or entity+UUID, cursor proof, slot count, contiguous slot entries.
        var b=ByteBuffer.allocate(1+4+4+16+4+8+4+1+2+level.length+(merchant?20:12)+1+(cursor==null?0:9)+2+slots.size()*9+2+quotes.size()*33+(furnace?36*9:0));
        b.put((byte)(cursor==null?1:3)).putInt(ticket).putInt(actor)
            .putLong(identity.getMostSignificantBits()).putLong(identity.getLeastSignificantBits())
            .putInt(menu).putLong(generation).putInt(state).put((byte)source.kind())
            .putShort((short)level.length).put(level);
        if (merchant) b.putInt(source.entity()).putLong(source.uuid().getMostSignificantBits())
                .putLong(source.uuid().getLeastSignificantBits());
        else b.putInt(source.x()).putInt(source.y()).putInt(source.z());
        b.put((byte)(cursorEmpty?1:0));
        if(cursor!=null) putItem(b,cursor);
        b.putShort((short)slots.size());
        for (var slot:slots) putItem(b,slot);
        b.put((byte)totalQuotes).put((byte)quotes.size());
        for(var quote:quotes) {
            b.put((byte)quote.index()).putInt(quote.uses()).put((byte)(quote.stopped()?1:0));
            putItem(b,quote.costA());putItem(b,quote.costB());putItem(b,quote.result());
        }
        if(furnace) b.put(roles);
        return b.array();
    }
    static String placementKey(UUID owner, UUID world, int x, int y, int z) {
        return owner+":"+world+":"+x+":"+y+":"+z+":";
    }
    static UUID matchPlacement(String stored, UUID owner, UUID world, int x, int y, int z) {
        var prefix=placementKey(owner,world,x,y,z);
        if(stored==null || !stored.startsWith(prefix)) return null;
        try {
            var marker=UUID.fromString(stored.substring(prefix.length()));
            return stored.equals(prefix+marker) && !marker.equals(new UUID(0,0))?marker:null;
        } catch(IllegalArgumentException e) { return null; }
    }
    // Version 4 is the exact v3 extended chest receipt plus two UUIDs.
    // Existing receipts and non-chest sources retain their exact wire size.
    static byte[] placement(byte[] receipt, UUID world, UUID marker) {
        if(receipt==null || receipt.length<42 || receipt[0]!=3 || receipt[41]!=CHEST || world==null || marker==null)
            throw new IllegalArgumentException();
        var data=ByteBuffer.allocate(receipt.length+32).put(receipt);
        data.put(0,(byte)4).putLong(world.getMostSignificantBits()).putLong(world.getLeastSignificantBits())
            .putLong(marker.getMostSignificantBits()).putLong(marker.getLeastSignificantBits());
        return data.array();
    }
    static byte[] closed(int ticket,int actor,UUID identity,int menu,long generation){
        if(ticket==0||actor<=0||identity==null||menu<=0||menu>255||generation<=0)
            throw new IllegalArgumentException();
        return ByteBuffer.allocate(1+4+4+16+4+8).put((byte)2).putInt(ticket).putInt(actor)
            .putLong(identity.getMostSignificantBits()).putLong(identity.getLeastSignificantBits())
            .putInt(menu).putLong(generation).array();
    }
    private static void putItem(ByteBuffer b,Item item) {
        b.putInt(item.id()).putInt(item.count()).put((byte)(item.plain()?1:0));
    }
}

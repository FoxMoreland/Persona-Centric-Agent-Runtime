package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.util.ArrayDeque;
import java.util.UUID;

/** Receipts live with the actual save until the workbench confirms their event identity. */
final class WorkReceipts {
    static final String QUEUE="winefox_local.orders.events";
    private final ArrayDeque<JsonObject> pending=new ArrayDeque<>();
    private EntityMaid holder;
    private String binding;

    void bind(EntityMaid maid,String id){
        if(holder==maid&&id.equals(binding))return;
        pending.clear();holder=maid;binding=id;
        var data=maid.getPersistentData();
        if(data.contains(QUEUE)){
            for(var el:JsonParser.parseString(data.getString(QUEUE)).getAsJsonArray()){
                JsonObject event=el.getAsJsonObject();
                if(binding.equals(event.get("binding").getAsString()))pending.add(event);
            }
        }
    }

    void detach(){holder=null;binding=null;pending.clear();}

    int unseen(MaidJob job){
        int total=0;
        for(var e:pending)if(job.id().equals(e.get("job").getAsString()))total+=e.get("amount").getAsInt();
        return total;
    }

    private void persist(){
        if(pending.isEmpty()){holder.getPersistentData().remove(QUEUE);return;}
        JsonArray list=new JsonArray();pending.forEach(list::add);
        holder.getPersistentData().putString(QUEUE,LocalWire.GSON.toJson(list));
    }

    boolean congested(){return pending.size()>=96;}
    JsonObject first(){return pending.peek();}
    void accept(String event){
        JsonObject next=pending.peek();
        if(next!=null&&next.get("event").getAsString().equals(event)){
            pending.remove();persist();
        }
    }

    void record(MaidJob job,int amount,String kind,boolean end,String event){
        if(holder==null||!job.binding().equals(binding))return;
        JsonObject e=new JsonObject();
        e.addProperty("binding",binding);
        e.addProperty("event",event==null?UUID.randomUUID().toString():event);
        e.addProperty("job",job.id());e.addProperty("revision",job.revision());e.addProperty("mode",job.mode());
        e.addProperty("tick",holder.level().getGameTime());e.addProperty("amount",amount);
        e.addProperty("kind",kind);e.addProperty("terminal",end);
        if(kind.equals("art")&&MaidWork.forMaid(holder)!=null){
            e.addProperty("actual",MaidWork.forMaid(holder).usedArt());
        }
        if(kind.startsWith("gomoku_")){
            MaidWork work=MaidWork.forMaid(holder);
            if(work!=null)work.goods.describe(e);
        }
        pending.add(e);persist();
    }
}

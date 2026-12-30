package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.client.gui.entity.maid.ai.HistoryAIChatScreen;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;

@Mixin(value=HistoryAIChatScreen.class,remap=false)
public interface HistoryAccess {
    @Accessor("maid")
    EntityMaid winefox$target();
}
